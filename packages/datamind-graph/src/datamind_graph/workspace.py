"""Graph-only DataMind revisions: prepare privately, then atomically publish HEAD."""
from datetime import datetime,timezone
import hashlib
from pathlib import Path
import re
import shutil
import sqlite3
import uuid

from filelock import FileLock
import pandas as pd

from .config import safe_name
from .core.io import digest,read_json,write_json
from .core.contracts import DataSurface,IngestReceipt,SourceRef,SurfaceWriteResult
from .capabilities.graph.builder import GraphBuilder,validate_triples
from .capabilities.graph.store import put_graph

def file_sha(path):
    value=hashlib.sha256()
    with Path(path).open('rb') as source:
        for chunk in iter(lambda:source.read(4*1024*1024),b''):value.update(chunk)
    return value.hexdigest()

class Workspace:
    def __init__(self,settings,name):
        self.settings=settings;self.name=safe_name(name)
        self.root=settings.profile_root/'workspaces'/self.name
        self.root.mkdir(parents=True,exist_ok=True)
        (self.root/'revisions').mkdir(exist_ok=True)

    def head(self):return read_json(self.root/'HEAD.json',{}).get('revision')

    def manifest(self,revision=None):
        head=read_json(self.root/'HEAD.json',{})
        revision=revision or head.get('revision')
        if revision is None:raise ValueError('Workspace has no published Graph revision; build or import one first')
        if not re.fullmatch(r'r-[a-f0-9]{32}',revision):raise ValueError('Invalid revision identifier')
        if revision not in head.get('published',[head.get('revision')]):raise ValueError('Revision has not been published in this workspace')
        path=self.root/'revisions'/revision/'manifest.json'
        if not path.is_file():raise ValueError('Revision does not exist in this workspace')
        return read_json(path)

    def info(self):
        manifest=self.manifest()
        origin=manifest.get('origin') or {}
        scopes={}
        for source_id,version in manifest['source_versions'].items():
            imported=('sha256:'+digest([origin['graph_sha256'],source_id])
                      if origin.get('kind')=='trusted-grep-v2-index' else None)
            scopes[source_id]=({'kind':'imported_graph_fingerprint',
                'inputs':['graph_pickle_sha256','source_id'],'comparable_to_raw_file_sha256':False}
                if version==imported else {'kind':'source_text_or_upstream_version',
                'comparable_to_raw_file_sha256':None})
        return {**manifest,'source_version_scope':scopes,
            'source_identity_note':'Imported graph fingerprints identify the imported graph and source ID, '
            'not raw file bytes. Native ingests hash UTF-8 source text; other imported versions may '
            'follow upstream schemes. Verify the source-to-workspace mapping and input representation '
            'separately. A difference from a raw file checksum alone does not prove staleness.'}

    def revision_dir(self,revision=None):return self.root/'revisions'/self.manifest(revision)['revision']

    def sources(self,revision=None):
        if revision is None and self.head() is None:return {}
        return read_json(self.revision_dir(revision)/'sources.json',{})

    def history(self):
        head=read_json(self.root/'HEAD.json',{})
        values=[read_json(self.root/'revisions'/key/'manifest.json') for key in head.get('published',[head['revision']] if head.get('revision') else [])]
        return sorted([{'revision':m['revision'],'parent_revision':m['parent_revision'],'created_at':m['created_at'],
                        'stats':m['stats'],'sources':len(m['source_versions'])} for m in values],key=lambda m:m['created_at'])

    def _receipt(self,revision,parent,sources,stats,status='stored'):
        versions={k:v['version'] for k,v in sources.items()}
        typed=IngestReceipt(profile=self.settings.profile,revision=revision,
            source=SourceRef(source_id='workspace:'+self.name,kind='triples',checksum='sha256:'+digest(versions)),
            results=[SurfaceWriteResult(surface=DataSurface.GRAPH,operation='publish_graph_revision',status=status,
                items_written=stats['facts'] if status=='stored' else 0,details={'workspace':self.name,'stats':stats})])
        receipt=typed.model_dump(mode='json')
        receipt.update(workspace=self.name,parent_revision=parent,surfaces=['graph'],status=status,stats=stats,
                       source_versions=versions,ok=typed.ok)
        write_json(self.root/'receipts'/(receipt['receipt_id']+'.json'),receipt)
        return receipt

    def _publish(self,staging,sources,parent,stats,origin=None):
        pipeline=self.settings.pipeline()
        revision_input=[[(k,v['version'],digest(v['chunks'])) for k,v in sorted(sources.items())],pipeline,origin]
        artifacts=[]
        for source in sources.values():
            rows=[t for c in source['chunks'] for t in c['triples']]
            artifacts.append(put_graph(self.root,rows))
        index=staging/'index'
        checksums={str(p.relative_to(index)):file_sha(p) for p in index.rglob('*') if p.is_file()}
        revision='r-'+digest([revision_input,checksums])[:32]
        manifest=dict(revision=revision,parent_revision=parent,created_at=datetime.now(timezone.utc).isoformat(),
                      surfaces=['graph'],engine='integrated-grep-v2',pipeline=pipeline,
                      source_versions={k:v['version'] for k,v in sources.items()},graph_artifacts=artifacts,
                      index_sha256=checksums,stats=stats,origin=origin)
        write_json(staging/'sources.json',sources);write_json(staging/'manifest.json',manifest)
        destination=self.root/'revisions'/revision
        if destination.exists():
            existing=read_json(destination/'manifest.json')
            if existing['index_sha256']!=checksums:raise ValueError('Same logical revision produced a different graph artifact')
            shutil.rmtree(staging)
        else:staging.rename(destination)
        if self.head()!=parent:raise RuntimeError('Workspace changed before publication; previous HEAD was preserved')
        receipt=self._receipt(revision,parent,sources,stats)
        previous=read_json(self.root/'HEAD.json',{})
        published=previous.get('published',[previous['revision']] if previous.get('revision') else [])
        if revision not in published:published.append(revision)
        write_json(self.root/'HEAD.json',{'revision':revision,'published':published})
        return receipt

    def update(self,documents=(),delete_sources=(),expected_revision=None):
        if self.settings.read_only:raise PermissionError('Graph server is read-only')
        with FileLock(str(self.root/'writer.lock'),timeout=600):
            parent=self.head()
            if expected_revision is not None and parent!=expected_revision:raise ValueError('Expected revision does not match HEAD')
            if parent and self.manifest(parent)['pipeline']!=self.settings.pipeline():
                raise ValueError('Graph pipeline configuration changed; build a separate workspace to avoid mixing extraction/model identities')
            sources=self.sources();builder=GraphBuilder(self.settings,self.root)
            staging=self.root/'staging'/uuid.uuid4().hex;staging.mkdir(parents=True)
            try:
                changed=False
                for key in delete_sources:
                    if key not in sources:raise ValueError('Unknown source: '+key)
                    del sources[key];changed=True
                for document in documents:
                    prior=sources.get(document['source_id'])
                    if prior and prior.get('text')==document['text'] and prior.get('uri')==document.get('uri') and document.get('triples') is None:continue
                    prepared=builder.prepare_source(document)
                    if prior!=prepared:changed=True
                    sources[document['source_id']]=prepared
                if not changed and parent:
                    shutil.rmtree(staging)
                    return self._receipt(parent,parent,sources,self.manifest(parent)['stats'],status='unchanged')
                stats=builder.build(sources,staging/'index')
                return self._publish(staging,sources,parent,stats)
            finally:
                builder.close()
                if staging.exists():shutil.rmtree(staging)

    def import_index(self,snapshot,llm_cache=None,expected_graph_sha256=None):
        """Operator-only import: trusted pickle, self-contained copy, never an MCP tool."""
        if self.settings.read_only:raise PermissionError('Graph server is read-only')
        snapshot=Path(snapshot).resolve();actual=file_sha(snapshot/'graph.pickle')
        if expected_graph_sha256 and actual!=expected_graph_sha256:raise ValueError('Import graph SHA256 mismatch')
        with FileLock(str(self.root/'writer.lock'),timeout=600):
            parent=self.head()
            if parent is not None:raise ValueError('Import requires a new workspace')
            staging=self.root/'staging'/uuid.uuid4().hex;index=staging/'index';index.mkdir(parents=True)
            try:
                tables={}
                for kind in ['chunk','entity','fact']:
                    frame=pd.read_parquet(snapshot/(kind+'_embeddings')/('vdb_'+kind+'.parquet'),columns=['hash_id','content'])
                    target=index/(kind+'_embeddings');target.mkdir()
                    frame.to_parquet(target/('vdb_'+kind+'.parquet'),index=False);tables[kind]=frame
                shutil.copy2(snapshot/'graph.pickle',index/'graph.pickle')
                state=read_json(snapshot/'openie_state.json');metadata=read_json(snapshot/'chunk_metadata.json',{})
                state_by_id={r['idx']:r for r in state['docs']};sources={};legacy_invalid=[]
                for row in tables['chunk'].itertuples(index=False):
                    previous=metadata.get(row.hash_id,{})
                    sid=str(previous.get('source_id') or previous.get('source') or 'imported-corpus')
                    version=str(previous.get('source_version') or 'sha256:'+digest([actual,sid]))
                    meta={**previous,'source_id':sid,'source_version':version,
                          'locator':previous.get('locator') or {'source_id':sid,'chunk_id':row.hash_id}}
                    source=sources.setdefault(sid,dict(source_id=sid,version=version,uri=previous.get('source'),text=None,chunks=[]))
                    facts=[]
                    for raw in state_by_id[row.hash_id]['extracted_triples']:
                        try:facts.extend(validate_triples([raw]))
                        except ValueError as error:
                            # Keep the frozen engine graph/table/state byte semantics.
                            # Invalid legacy assertions cannot enter DataMind's typed
                            # relationship API; retain their full raw support separately.
                            legacy_invalid.append(dict(chunk_id=row.hash_id,source_id=sid,triple=raw,error=str(error)))
                    for t in facts:
                        t['source']=sid;t['evidence']=[dict(source_id=sid,source_version=version,locator=meta['locator'],method='extracted',pipeline_version='imported-grep-v2')]
                    source['chunks'].append(dict(id=row.hash_id,content=row.content,triples=facts,
                        entities=state_by_id[row.hash_id].get('extracted_entities',[]),metadata=meta))
                    metadata[row.hash_id]=meta
                write_json(index/'openie_state.json',state);write_json(index/'chunk_metadata.json',metadata)
                write_json(index/'legacy_assertions.json',legacy_invalid)
                if llm_cache:
                    cache_root=self.root/'llm_cache';cache_root.mkdir(exist_ok=True)
                    cache_name=self.settings.llm_model.replace('/','_')+'_cache.sqlite'
                    with sqlite3.connect(Path(llm_cache).resolve().as_uri()+'?mode=ro',uri=True) as src:
                        with sqlite3.connect(cache_root/cache_name) as dest:src.backup(dest)
                import igraph as ig
                graph=ig.Graph.Read_Pickle(str(index/'graph.pickle'))
                stats=dict(passages=len(tables['chunk']),entities=len(tables['entity']),facts=len(tables['fact']),
                           graph_edges=graph.ecount(),online_embedding_calls=0,offline_synonym_edges='preserved_from_import',
                           legacy_untyped_assertions=len(legacy_invalid))
                return self._publish(staging,sources,parent,stats,origin={'kind':'trusted-grep-v2-index','graph_sha256':actual})
            finally:
                if staging.exists():shutil.rmtree(staging)

"""DataMind's Graph implementation. grep-v2 executes in this process and package."""
import asyncio
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import copy
from datetime import datetime,timezone
import logging
import os
from pathlib import Path
import shutil
import threading
import uuid

from datamind_graph.core.io import digest,read_json,write_json
from datamind_graph.workspace import Workspace,file_sha
from .builder import llm_for,model_config,validate_triples
from datamind_graph._workspace_graph import GraphView

log=logging.getLogger(__name__)

class GraphService:
    def __init__(self,settings):
        self.settings=settings
        self._workers=ThreadPoolExecutor(max_workers=2,thread_name_prefix='datamind-graph-build')
        self._lock=threading.RLock();self._engines=OrderedDict();self._query_locks={};self._futures={}
        self._query_slots=threading.BoundedSemaphore(settings.query_workers)
        self.jobs=settings.profile_root/'jobs';self.jobs.mkdir(parents=True,exist_ok=True)

    def workspace(self,name):return Workspace(self.settings,name)

    def construction_compatible(self,manifest):
        return (manifest.get('pipeline')==self.settings.pipeline()
                and manifest.get('origin') is None
                and manifest.get('stats',{}).get('construction_policy')=='source_explicit_grep_alias_v1')

    def workspace_info(self,workspace):
        manifest=self.workspace(workspace).info()
        return {**manifest,'construction_compatible':self.construction_compatible(manifest)}

    def _require_current_construction(self,manifest):
        if not self.construction_compatible(manifest):
            raise ValueError('This revision uses a legacy or imported construction method. '
                'Create a new workspace and submit the original documents to build the bundled native grep graph; '
                'the old revision is retained for history and operator inspection.')

    def list_workspaces(self):
        root=self.settings.profile_root/'workspaces'
        if not root.exists():return []
        result=[]
        for p in sorted(root.iterdir()):
            if not p.is_dir():continue
            ws=self.workspace(p.name)
            if ws.head():
                m=ws.manifest();result.append(dict(workspace=p.name,revision=m['revision'],stats=m['stats'],
                    construction_compatible=self.construction_compatible(m)))
        return result

    def submit(self,workspace,documents=(),delete_sources=(),expected_revision=None):
        if self.settings.read_only:raise PermissionError('Graph server is read-only')
        ws=self.workspace(workspace)
        if len(documents)>100:raise ValueError('At most 100 documents may be submitted in one build')
        seen=set();normalized=[]
        for d in documents:
            if set(d)-{'source_id','text','uri','triples'}:raise ValueError('Unknown document fields')
            sid=d.get('source_id');text=d.get('text')
            if not isinstance(sid,str) or not 1<=len(sid)<=300:raise ValueError('source_id must be a nonempty string, up to 300 characters')
            if sid in seen:raise ValueError('Duplicate source_id in build request')
            if not isinstance(text,str) or not text.strip():raise ValueError('Document text must be nonempty')
            if len(text.encode())>20*1024*1024:raise ValueError('Document exceeds 20 MiB')
            if d.get('uri') is not None and not isinstance(d['uri'],str):raise ValueError('uri must be a string')
            if d.get('triples') is not None:validate_triples(d['triples'])
            seen.add(sid);normalized.append(copy.deepcopy(d))
        if not normalized and not delete_sources:raise ValueError('Supply documents or source IDs to remove')
        if len(delete_sources)>100 or any(not isinstance(s,str) or not s for s in delete_sources):raise ValueError('Invalid source IDs')
        if len(set(delete_sources))!=len(delete_sources):raise ValueError('Duplicate deletion IDs')
        job=uuid.uuid4().hex
        args=dict(documents=normalized,delete_sources=list(delete_sources),expected_revision=expected_revision)
        write_json(self.jobs/(job+'.input.json'),dict(workspace=workspace,arguments=args))
        state=dict(job_id=job,workspace=workspace,status='queued',process_id=os.getpid(),created_at=datetime.now(timezone.utc).isoformat())
        write_json(self.jobs/(job+'.json'),state)
        def execute():
            write_json(self.jobs/(job+'.json'),dict(state,status='running'))
            try:
                result=ws.update(**args)
                value=dict(state,status='passed',result=result,finished_at=datetime.now(timezone.utc).isoformat())
            except Exception as error:
                message=str(error)
                for key in ['DATAMIND_GRAPH_API_KEY','API_KEY','OPENAI_API_KEY']:
                    if os.environ.get(key):message=message.replace(os.environ[key],'[REDACTED]')
                log.error('Graph build %s failed (%s): %s',job,type(error).__name__,message)
                value=dict(state,status='failed',error=message[:1500],error_type=type(error).__name__)
            write_json(self.jobs/(job+'.json'),value)
            return value
        self._futures[job]=self._workers.submit(execute)
        return dict(job_id=job,workspace=workspace,status='queued')

    def status(self,job_id):
        if len(job_id)!=32 or any(c not in '0123456789abcdef' for c in job_id):raise ValueError('Invalid job ID')
        value=read_json(self.jobs/(job_id+'.json'))
        if value is None:raise ValueError('Unknown build job in this profile')
        if value['status'] in {'queued','running'}:
            try:os.kill(value['process_id'],0)
            except ProcessLookupError:
                value.update(status='interrupted',error='Worker process exited; resubmit the same sources to reuse completed extraction checkpoints')
                write_json(self.jobs/(job_id+'.json'),value)
        return value

    def ingest_path(self,workspace,path,expected_revision=None):
        resolved=Path(path).expanduser().resolve()
        allowed=[*self.settings.allowed_roots,self.settings.data_root]
        if not any(resolved.is_relative_to(p) for p in allowed):raise PermissionError('Server path is outside configured Graph import roots; send document text instead')
        candidates=sorted(p for p in resolved.rglob('*') if p.is_file()) if resolved.is_dir() else [resolved]
        if len(candidates)>100:raise ValueError('Use batches of at most 100 files')
        documents=[]
        for p in candidates:
            p=p.resolve()
            if not any(p.is_relative_to(r) for r in allowed):raise PermissionError('Source symlink leaves configured import roots')
            if not p.is_file() or p.stat().st_size>20*1024*1024:raise ValueError('Missing or oversized source file')
            if p.suffix.lower()=='.pdf':
                from pypdf import PdfReader
                text='\n'.join(page.extract_text() or '' for page in PdfReader(str(p)).pages)
            elif p.suffix.lower()=='.docx':
                from docx import Document
                text='\n'.join(p.text for p in Document(str(p)).paragraphs)
            elif p.suffix.lower() in {'.txt','.md','.rst','.json','.jsonl','.csv','.tsv'}:text=p.read_text(encoding='utf-8-sig')
            else:raise ValueError('Unsupported Graph source format: '+p.suffix)
            documents.append(dict(source_id='file:'+digest(str(p)),text=text,uri=str(p)))
        return self.submit(workspace,documents=documents,expected_revision=expected_revision)

    @contextmanager
    def _engine(self,workspace,revision):
        ws=self.workspace(workspace);manifest=ws.manifest(revision);key=(workspace,manifest['revision'])
        with self._lock:
            entry=self._engines.get(key)
            if entry is None:
                from .adaptive_evidence import AdaptiveEvidenceHippoRAG as SelectedGrepHippoRAG
                from ._engine.adapters import StrictRerankLLM,StrictNativeFilter,QAOutputAdapter
                index=ws.revision_dir(manifest['revision'])/'index'
                for name,checksum in manifest['index_sha256'].items():
                    if file_sha(index/name)!=checksum:raise ValueError('Graph revision artifact failed integrity verification')
                cache=ws.root/'native_query_llm_cache'/digest(self.settings.pipeline());llm=llm_for(self.settings,cache)
                lexical=ws.root/'lexical'/manifest['revision']/(str(os.getpid())+'-'+uuid.uuid4().hex[:8])
                try:
                    engine=SelectedGrepHippoRAG(model_config(self.settings,cache),index,lexical,llm=llm)
                    adapter=StrictRerankLLM(llm)
                    engine.rerank_filter.llm_infer_fn=adapter.infer
                    engine.rerank_filter.default_gen_kwargs['max_new_tokens']=1024
                    engine.rerank_filter=StrictNativeFilter(engine.rerank_filter,adapter)
                    engine.qa_llm=QAOutputAdapter(llm,self.settings.qa_max_tokens)
                except BaseException:
                    llm.openai_client.close();shutil.rmtree(lexical,ignore_errors=True);raise
                entry={'engine':engine,'active':0,'lexical':lexical};self._engines[key]=entry
            self._engines.move_to_end(key);entry['active']+=1
        try:yield entry['engine'],manifest
        finally:
            with self._lock:
                entry['active']-=1
                for old in list(self._engines):
                    if len(self._engines)<=8:break
                    item=self._engines[old]
                    if item['active']==0:
                        item['engine'].close();shutil.rmtree(item['lexical'],ignore_errors=True);del self._engines[old]

    def query(self,workspace,question,revision=None,answer=False):
        if not question.strip() or len(question)>20000:raise ValueError('Question must be nonempty and no longer than 20,000 characters')
        ws=self.workspace(workspace);m=ws.manifest(revision)
        self._require_current_construction(m)
        if not m['stats']['passages']:
            return dict(workspace=workspace,revision=m['revision'],surface='graph',question=question,passages=[],graph_seeds=[],online_embedding_calls=0,**({'answer':'The graph contains no source passages.'} if answer else {}))
        key=(workspace,m['revision'],digest(question))
        with self._lock:lock=self._query_locks.setdefault(key,threading.Lock())
        with lock,self._query_slots,self._engine(workspace,m['revision']) as (engine,manifest):
            solution=engine.retrieve([question])[0]
            trace=copy.deepcopy(engine.prepare_query(question)['optimization_trace'])
            ids=trace['selected_document_ids'];passages=[]
            for i,text,score,meta in zip(ids,solution.docs,solution.doc_scores,solution.doc_metadata):
                passages.append(dict(id=engine.passage_node_keys[i],text=text,score=float(score),
                    source_id=meta.get('source_id'),source_version=meta.get('source_version'),
                    locator=meta.get('locator',{}),origins=meta.get('origins',[meta])))
            result=dict(surface='graph',workspace=workspace,revision=manifest['revision'],question=question,
                        passages=passages,graph_seeds=solution.graph_seeds,retrieval_trace=trace,
                        online_embedding_calls=engine.embedding_model.calls)
            if answer:
                solutions,_,metadata=engine.qa([solution])
                if metadata[0].get('finish_reason')!='stop' or not solutions[0].answer.strip():raise RuntimeError('Graph answer is unfinished')
                result.update(answer=solutions[0].answer,generation_metadata=metadata[0])
            if engine.embedding_model.calls:raise AssertionError('Online embedding invariant violated')
            with engine._query_lock:engine._queries.pop(question,None)
            return result

    def graph_read(self,workspace,method,revision=None,**kwargs):
        ws=self.workspace(workspace);manifest=ws.manifest(revision)
        self._require_current_construction(manifest)
        view=GraphView(ws.root,manifest['graph_artifacts'])
        try:
            if method=='schema':value=view.schema()
            else:value=[v.model_dump(mode='json') for v in asyncio.run(getattr(view,method)(**kwargs))]
            return dict(surface='graph',workspace=workspace,revision=manifest['revision'],result=value)
        finally:view.db.close()

    def close(self):
        self._workers.shutdown(wait=True)
        with self._lock:
            for entry in self._engines.values():
                entry['engine'].close();shutil.rmtree(entry['lexical'],ignore_errors=True)
            self._engines.clear()

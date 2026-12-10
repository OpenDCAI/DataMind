"""DataMind staging connected to the bundled, validated grep-v2 construction chain."""
import hashlib
import logging
from pathlib import Path
import threading
import time

from datamind_graph.core.io import digest, read_json, write_json
from datamind_graph.core.protocols import GraphTriple
from .tokenization import chunk_text, TOKENIZER_ID
from .identity import PIPELINE_VERSION, GRAPH_POLICY
from ._engine.llm.openai_gpt import CacheOpenAI
from ._engine.utils.config_utils import BaseConfig
from ._engine.utils.misc_utils import Chunk, compute_mdhash_id
from ._engine.information_extraction import OpenIE
from ._engine.adapters import StrictExtraction
from ._engine.lexical_construction import LexicalGraphCore
from .extraction_prompt_versions.prompt_versions import VersionedManager

log = logging.getLogger(__name__)


def model_config(settings, cache):
    return BaseConfig(save_dir=str(cache), llm_name=settings.llm_model,
        llm_base_url=settings.llm_base_url, llm_api_key_env=settings.llm_key_env,
        retrieval_top_k=5, linking_top_k=5, qa_top_k=5, max_qa_steps=1,
        max_new_tokens=2048, temperature=settings.generation_temperature,
        max_retry_attempts=1)


def llm_for(settings, cache):
    llm = CacheOpenAI(cache_dir=str(cache), global_config=model_config(settings, cache), max_retries=1)
    llm.batch_upsert_llm_config({'generate_params': {
        **llm.llm_config.generate_params, 'reasoning_effort': settings.reasoning_effort}})
    return llm


class ExtractionTransport:
    """Same-request transient-error retries used by the verified construction run."""
    def __init__(self, llm):
        self.llm = llm
        self.global_config = llm.global_config

    def infer(self, *args, **kwargs):
        from openai import APIConnectionError, APITimeoutError
        for attempt in range(6):
            try:
                return self.llm.infer(*args, **kwargs)
            except Exception as error:
                retryable = (getattr(error, 'status_code', None) in [429, 500, 502, 503, 504]
                             or isinstance(error, (APIConnectionError, APITimeoutError)))
                if not retryable or attempt == 5:
                    raise
                delay = min(5 * 2 ** attempt, 45)
                log.warning('Extraction transport retry %s (%s), waiting %ss',
                            attempt + 1, type(error).__name__, delay)
                time.sleep(delay)


def validate_triples(values):
    if not isinstance(values, list):
        raise ValueError('triples must be a list')
    result = []
    for value in values:
        if isinstance(value, dict):
            value = GraphTriple(**value).model_dump(mode='json')
        elif isinstance(value, (list, tuple)) and len(value) == 3:
            value = GraphTriple(subject=value[0], relation=value[1], object=value[2]).model_dump(mode='json')
        else:
            raise ValueError('Every fact must be a triple or a typed GraphTriple object')
        result.append(value)
    return result


class GraphBuilder:
    def __init__(self, settings, workspace_root):
        self.settings = settings
        self.root = Path(workspace_root)
        self.cache = self.root / 'native_extraction_llm_cache' / digest(settings.pipeline())
        self.checkpoints = self.root / 'native_extractions_v2'
        self.checkpoints.mkdir(parents=True, exist_ok=True)
        self._llm = None
        self._openie = None
        self._llm_lock = threading.Lock()

    def close(self):
        if self._llm:
            self._llm.openai_client.close()

    def openie(self):
        with self._llm_lock:
            if self._openie is None:
                self._llm = llm_for(self.settings, self.cache)
                self._openie = OpenIE(StrictExtraction(ExtractionTransport(self._llm)),
                    max_workers=self.settings.extraction_workers,
                    ner_max_tokens=2048, triple_max_tokens=4096)
                version = self.settings.pipeline()['extraction_prompt_version']
                self._openie.prompt_template_manager=VersionedManager(version,self._openie.prompt_template_manager)
            return self._openie

    def extract_chunks(self, contents):
        result, missing = {}, {}
        for content in contents:
            cid = compute_mdhash_id(content, prefix='chunk-')
            key = digest([content, self.settings.pipeline(), 'native-ner-triples-v2'])
            old = read_json(self.checkpoints / (key + '.json'))
            if old is not None:
                if old.get('pipeline') != self.settings.pipeline() or old.get('content') != content:
                    raise ValueError('Extraction checkpoint identity mismatch')
                result[cid] = old
            else:
                missing[cid] = {'content': content, 'checkpoint_key': key}
        keys = sorted(missing)
        for start in range(0, len(keys), 32):
            batch = {cid: missing[cid] for cid in keys[start:start + 32]}
            ner, triples = self.openie().batch_openie(batch)
            for cid, item in batch.items():
                if ner[cid].metadata.get('error') or triples[cid].metadata.get('error'):
                    raise RuntimeError('Incomplete native OpenIE extraction: ' + cid)
                row = dict(content=item['content'], pipeline=self.settings.pipeline(),
                    entities=ner[cid].unique_entities, native_triples=triples[cid].triples,
                    extraction_metadata={'ner': ner[cid].metadata, 'triples': triples[cid].metadata})
                write_json(self.checkpoints / (item['checkpoint_key'] + '.json'), row)
                result[cid] = row
        return result

    def extract(self, content):
        return self.extract_chunks([content])[compute_mdhash_id(content, prefix='chunk-')]

    def prepare_source(self, document):
        source_id, text = document['source_id'], document['text']
        version = 'sha256:' + hashlib.sha256(text.encode()).hexdigest()
        chunks = list(chunk_text(text, self.settings))
        contents = [f'{i}:{content}' for i, (content, _, _) in enumerate(chunks)]
        explicit = document.get('triples')
        if explicit is not None:
            if len(chunks) > 1:
                raise ValueError('Prepared triples require one source chunk; omit triples to extract a long source by chunk')
            typed = validate_triples(explicit)
            raw = [[t['subject'], t['relation'], t['object']] for t in typed]
            extracted = {compute_mdhash_id(c, prefix='chunk-'):
                dict(entities=[], native_triples=raw, extraction_metadata={'method': 'explicit'}) for c in contents}
        else:
            extracted = self.extract_chunks(contents)
        prepared = []
        for content, (_, lo, hi) in zip(contents, chunks):
            cid = compute_mdhash_id(content, prefix='chunk-')
            data = extracted[cid]
            locator = {'uri': document.get('uri') or source_id, 'char_start': lo, 'char_end': hi,
                       'rendering': 'bge-wordpiece-decoded-with-integer-prefix'}
            metadata = dict(source_id=source_id, source_version=version,
                source=document.get('uri') or source_id, locator=locator)
            facts, untyped = [], []
            for number, raw in enumerate(data['native_triples']):
                try:
                    t = dict(typed[number]) if explicit is not None else validate_triples([raw])[0]
                except ValueError as error:
                    untyped.append(dict(triple=raw, error=str(error)))
                    continue
                t['source'] = source_id
                t['evidence'] = [dict(source_id=source_id, source_version=version, locator=locator,
                    method='explicit' if explicit is not None else 'extracted', pipeline_version=PIPELINE_VERSION)]
                facts.append(t)
            prepared.append(dict(id=cid, content=content, triples=facts,
                native_triples=data['native_triples'], entities=data['entities'], metadata=metadata,
                extraction_metadata=data['extraction_metadata'], untyped_assertions=untyped))
        return dict(source_id=source_id, version=version, uri=document.get('uri'), text=text, chunks=prepared)

    def build(self, sources, destination):
        destination = Path(destination)
        if destination.exists() and any(destination.iterdir()):
            raise ValueError('Native construction requires an empty staging index')
        destination.mkdir(parents=True, exist_ok=True)
        chunks, origins, rows, untyped = {}, {}, {}, []
        for _, source in sorted(sources.items()):
            for row in source['chunks']:
                if 'native_triples' not in row:
                    raise ValueError('Legacy source extraction cannot enter the native grep build; rebuild from raw sources')
                cid = row['id']
                if cid in rows and rows[cid]['extracted_triples'] != row['native_triples']:
                    raise ValueError('Duplicate passage has conflicting extraction records')
                origins.setdefault(cid, []).append(row['metadata'])
                chunks.setdefault(cid, row['content'])
                rows[cid] = dict(idx=cid, extracted_entities=row['entities'], extracted_triples=row['native_triples'])
                untyped.extend(dict(chunk_id=cid, source_id=source['source_id'], **item)
                               for item in row.get('untyped_assertions', []))
        docs = [Chunk(content=content, source_id=origins[cid][0]['source_id'],
            metadata={**origins[cid][0], 'origins': origins[cid]}) for cid, content in chunks.items()]
        config = model_config(self.settings, destination)
        config.embedding_model_name = 'NoEncoder/grep_graph'
        config.force_index_from_scratch = True
        graph = LexicalGraphCore(config, destination, rows)
        graph.index(docs)
        if not (destination / 'graph.pickle').exists():
            graph.add_synonymy_edges()
            graph.save_igraph()
        assert graph.embedding_model.calls == 0
        write_json(destination / 'untyped_assertions.json', untyped)
        write_json(destination / 'index_manifest.json', dict(
            pipeline=self.settings.pipeline(), constructor='bundled-native-grep-v2',
            construction_policy=GRAPH_POLICY, tokenizer=TOKENIZER_ID,
            initial_index_empty=True, historical_graph_import=False,
            construction_embedding_calls=0, vector_columns=0, placeholder_vectors=False))
        return dict(passages=len(chunks), entities=len(graph.entity_embedding_store.get_all_ids()),
            facts=len(graph.fact_embedding_store.get_all_ids()), graph_edges=graph.graph.ecount(),
            offline_synonym_edges=0, lexical_alias_supports=len(graph.lexical_alias_receipts),
            construction_policy=GRAPH_POLICY, construction_embedding_calls=0,
            online_embedding_calls=0, untyped_assertions=len(untyped))

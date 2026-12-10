"""Graph-only deployment configuration; secrets remain in the server environment."""
from dataclasses import dataclass,field
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit,urlunsplit

def application_directory(variable, xdg_variable, default):
    if configured := os.environ.get(variable):
        return Path(configured).expanduser().resolve()
    base = Path(os.environ.get(xdg_variable) or (Path.home() / default)).expanduser()
    return (base / 'datamind-graph').resolve()


def default_log_directory():
    if configured := os.environ.get('DATAMIND__LOGGING__DIRECTORY'):
        return Path(configured).expanduser().resolve()
    return application_directory('DATAMIND_GRAPH_STATE_ROOT', 'XDG_STATE_HOME', '.local/state') / 'logs'


def safe_name(value):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}',value) or '..' in value:
        raise ValueError('Workspace/profile names must be simple identifiers, without path traversal')
    return value

def normalize_api_base(value):
    if not value:return ''
    p=urlsplit(value.strip())
    if p.scheme not in {'http','https'} or not p.netloc or p.username or p.password or p.query or p.fragment:
        raise ValueError('API base must be an HTTP(S) URL without credentials or query parameters')
    path=p.path.rstrip('/')
    for suffix in ['/chat/completions','/responses','/models']:
        if path.endswith(suffix):path=path[:-len(suffix)];break
    return urlunsplit((p.scheme,p.netloc,path,'','')).rstrip('/')

@dataclass
class DataSettings:
    data_root:Path=field(default_factory=lambda:application_directory('DATAMIND_DATA_ROOT', 'XDG_DATA_HOME', '.local/share'))
    profile:str=field(default_factory=lambda:os.environ.get('DATAMIND_PROFILE','default'))
    llm_model:str=field(default_factory=lambda:os.environ.get('DATAMIND_GRAPH_MODEL','hy4'))
    llm_base_url:str=field(default_factory=lambda:normalize_api_base(os.environ.get('DATAMIND_GRAPH_API_URL', '')))
    llm_key_env:str='DATAMIND_GRAPH_API_KEY'
    generation_temperature:float=.7
    reasoning_effort:str='none'
    qa_max_tokens:int=4096
    chunk_tokens:int=256
    chunk_overlap:int=32
    extraction_workers:int=16
    query_workers:int=8
    synonym_embeddings:bool=field(default_factory=lambda:os.environ.get('DATAMIND_GRAPH_OFFLINE_SYNONYMS','false').lower()=='true')
    read_only:bool=False
    log_directory:Path=field(default_factory=default_log_directory)
    allowed_roots:tuple=field(default_factory=lambda:tuple(Path(p).expanduser().resolve() for p in os.environ.get('DATAMIND_GRAPH_ALLOWED_ROOTS','').split(os.pathsep) if p))

    extraction_profile: str | None = field(default_factory=lambda: os.environ.get('DATAMIND_GRAPH_EXTRACTION_PROFILE'))

    def __post_init__(self):
        safe_name(self.profile)
        self.data_root=Path(self.data_root).resolve()
        self.log_directory=Path(self.log_directory).resolve()
        if not 0<=self.chunk_overlap<self.chunk_tokens:raise ValueError('Invalid chunk overlap')
        if self.synonym_embeddings:
            raise ValueError('This build uses native grep construction without embeddings; remove DATAMIND_GRAPH_OFFLINE_SYNONYMS=true')
        if self.extraction_workers<1:raise ValueError('extraction_workers must be positive')

    @property
    def profile_root(self):return self.data_root/'profiles'/self.profile

    def pipeline(self):
        from .capabilities.graph.identity import construction_identity
        from .capabilities.graph.extraction_prompt_versions.model_profile import profile_for_model
        prompt=profile_for_model(self.llm_model, self.extraction_profile)
        return dict(**construction_identity(),model=self.llm_model,endpoint=self.llm_base_url,
                    chunk_tokens=self.chunk_tokens,chunk_overlap=self.chunk_overlap,
                    chunk_prefix='integer-index:decoded-wordpiece',
                    generation_temperature=self.generation_temperature,reasoning_effort=self.reasoning_effort,
                    extraction_prompt_version=prompt['version'],extraction_prompt_sha256=prompt['sha256'],
                    extraction_terminal_policy='final-json-valid-triples-v1',extraction_format_max_attempts=3,
                    ner_max_tokens=2048,triple_max_tokens=4096,
                    construction_embeddings=False,synonym_embeddings=False)

    def public(self):
        return dict(surfaces=['graph'],profile=self.profile,engine='integrated-grep-v2',
                    model=self.llm_model,online_retrieval_embeddings=False,
                    construction_embeddings=False,offline_synonym_embeddings=False,
                    construction_method=self.pipeline()['version'],static_tokenizer='bundled-bge-wordpiece',
                    read_only=self.read_only)

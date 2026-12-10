"""Graph tools shared by the Python, CLI, and MCP interfaces."""
import asyncio
import copy
import hashlib
from datetime import datetime,timezone
import os
from pathlib import Path
import time
import uuid
from dataclasses import dataclass
from jsonschema import Draft202012Validator
from .config import DataSettings
from .core.contracts import ToolAccess
from .core.tools import ToolSpec,ToolRegistry
from .capabilities.graph.service import GraphService
from .core.io import write_json

@dataclass
class DataServices:
    graph:GraphService

class DataPlane:
    def __init__(self,settings):
        self.settings=settings;self.services=DataServices(GraphService(settings));self.tools=ToolRegistry()
        configured=os.environ.get('DATAMIND_GRAPH_TRACE_DIRECTORY')
        self.trace_directory=Path(configured).resolve() if configured else None
        if self.trace_directory:
            if not self.trace_directory.is_relative_to(settings.log_directory):
                raise ValueError('MCP traces must be below the runtime log directory')
            self.trace_directory.mkdir(parents=True,exist_ok=True)
        g=self.services.graph
        text={'type':'string','minLength':1,'maxLength':20000}
        workspace={'type':'string','pattern':'^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$'}
        revision={'type':['string','null'],'pattern':'^r-[a-f0-9]{32}$'}
        trace_tag={'type':'string','minLength':1,'maxLength':160,'pattern':'^[A-Za-z0-9][A-Za-z0-9_.:-]*$'}
        def add(name,description,handler,properties=None,required=(),write=False):
            if settings.read_only and write:return
            schema={'type':'object','properties':properties or {},'required':list(required),'additionalProperties':False}
            self.tools.add(ToolSpec(name,description,schema,handler,{'surface':'graph','access':'write' if write else 'read'}))
        base={'workspace':workspace,'revision':revision}
        add('graph_list_workspaces','List this server profile’s published graph workspaces.',g.list_workspaces)
        add('graph_workspace_info','Return the current immutable graph revision; pass its revision to subsequent reads.',
            g.workspace_info,{'workspace':workspace},['workspace'])
        add('graph_history','List retained Graph revisions. Earlier revisions remain readable.',
            lambda workspace:g.workspace(workspace).history(),{'workspace':workspace},['workspace'])
        add('graph_retrieve','Retrieve source passages using integrated grep-v2, fact filtering, PPR and passage selection. Returns evidence and revision; no final answer. Start with native source reading; use this tool when important evidence or relations remain unresolved. Verify retrieved claims in the original source and answer the requested question with the shortest complete response.',
            lambda trace_tag=None,**a:g.query(**a),{**base,'question':text,'trace_tag':trace_tag},['workspace','question'])
        add('graph_answer','Answer from integrated grep-v2 evidence using the configured model. Return the answer with its cited passages.',
            lambda trace_tag=None,**a:g.query(**a,answer=True),{**base,'question':text,'trace_tag':trace_tag},['workspace','question'])
        add('graph_schema','Show observed graph entity types and exact relation names.',lambda **a:g.graph_read(method='schema',**a),base,['workspace'])
        add('graph_search_entities','Find graph entities by label; this exact graph API never invokes an embedding model.',
            lambda workspace,query,top_k=5,revision=None:g.graph_read(workspace,'search_entities',revision,query=query,top_k=top_k),
            {**base,'query':text,'top_k':{'type':'integer','minimum':1,'maximum':20}},['workspace','query'])
        add('graph_neighbors','Return directed, typed relationships with source support. These are asserted edges, not PPR projection edges.',
            lambda workspace,entity,direction='both',limit=100,relation_filter=None,revision=None:g.graph_read(workspace,'neighbors',revision,entity=entity,direction=direction,limit=limit,relation_filter=relation_filter),
            {**base,'entity':text,'direction':{'enum':['in','out','both']},'limit':{'type':'integer','minimum':1,'maximum':500},
             'relation_filter':{'type':['array','null'],'items':{'type':'string'},'maxItems':100}},['workspace','entity'])
        add('graph_traverse','Explore bounded directed paths while preserving exact relations and evidence.',
            lambda workspace,start,max_hops=2,max_results=100,relation_filter=None,revision=None:g.graph_read(workspace,'traverse',revision,start=start,max_hops=max_hops,max_results=max_results,relation_filter=relation_filter),
            {**base,'start':text,'max_hops':{'type':'integer','minimum':1,'maximum':5},'max_results':{'type':'integer','minimum':1,'maximum':500},
             'relation_filter':{'type':['array','null'],'items':{'type':'string'},'maxItems':100}},['workspace','start'])
        add('graph_build_start','Build from original documents with bundled BGE WordPiece chunking, model-based OpenIE, native fact/passage edges and grep alias edges; no construction or retrieval embeddings. Publishes one complete Graph revision; poll graph_build_status. Use a new workspace for legacy/incompatible revisions. For remote connections, send local documents as text.',
            lambda workspace,documents,expected_revision=None:g.submit(workspace,documents=documents,expected_revision=expected_revision),
            {'workspace':workspace,'documents':{'type':'array','minItems':1,'maxItems':100,'items':{'type':'object'}},'expected_revision':revision},['workspace','documents'],write=True)
        add('graph_build_status','Inspect a build job and verify its passed/failed status and publication receipt.',g.status,{'job_id':{'type':'string','pattern':'^[a-f0-9]{32}$'}},['job_id'])
        add('graph_ingest_path','Import text/Markdown/CSV/PDF/DOCX files from configured SERVER import roots. Use graph_build_start to submit document text directly.',
            g.ingest_path,{'workspace':workspace,'path':text,'expected_revision':revision},['workspace','path'],write=True)
        add('graph_delete_sources','Retract only the listed sources’ managed support and publish a new Graph revision; other sources and historical readers are preserved.',
            lambda workspace,source_ids,expected_revision=None:g.submit(workspace,delete_sources=source_ids,expected_revision=expected_revision),
            {'workspace':workspace,'source_ids':{'type':'array','minItems':1,'maxItems':100,'items':{'type':'string','minLength':1}},'expected_revision':revision},['workspace','source_ids'],write=True)

    async def call(self,name,arguments=None):
        spec=self.tools.get(name.removeprefix('datamind_'))
        args={k:v for k,v in (arguments or {}).items() if v is not None}
        started=datetime.now(timezone.utc).isoformat();clock=time.monotonic()
        tagged=bool(args.get('trace_tag')) and spec.name in {'graph_retrieve','graph_answer'}
        trace_id=uuid.uuid4().hex if self.trace_directory else None
        secrets=[os.environ[k] for k in ['DATAMIND_GRAPH_API_KEY','API_KEY','OPENAI_API_KEY'] if os.environ.get(k)]
        def redact(value):
            if isinstance(value,str):
                for secret in secrets:value=value.replace(secret,'[REDACTED]')
                return value
            if isinstance(value,dict):return {k:('[REDACTED]' if k.lower() in {'api_key','password','authorization'} else redact(v)) for k,v in value.items()}
            if isinstance(value,list):return [redact(v) for v in value]
            return value
        if trace_id:
            audit_args=copy.deepcopy(args);documents=audit_args.get('documents')
            if isinstance(documents,list):
                for document in documents:
                    if isinstance(document,dict) and isinstance(document.get('text'),str):
                        text=document['text'];document['text']={'sha256':hashlib.sha256(text.encode()).hexdigest(),'characters':len(text)}
            audit=dict(trace_id=trace_id,tool=spec.name,arguments=redact(audit_args),profile=self.settings.profile,started_at=started)
            write_json(self.trace_directory/(trace_id+'.json'),dict(audit,status='running'))
        try:
            Draft202012Validator(spec.input_schema).validate(args)
            if self.settings.read_only and spec.access==ToolAccess.WRITE:raise PermissionError('Read-only Graph server')
            result=await asyncio.to_thread(spec.handler,**args)
        except Exception as error:
            if trace_id:
                write_json(self.trace_directory/(trace_id+'.json'),dict(audit,status='failed',
                    duration_seconds=time.monotonic()-clock,error=redact(str(error))))
            raise
        if tagged:
            result={**result,'trace_tag':args['trace_tag']}
            if trace_id:result={**result,'trace_id':trace_id}
        if trace_id:
            write_json(self.trace_directory/(trace_id+'.json'),dict(audit,status='passed',
                duration_seconds=time.monotonic()-clock,result=redact(result)))
        return result

    async def aclose(self):await asyncio.to_thread(self.services.graph.close)

async def build_data_plane(settings=None,*,enable=None):
    if enable is not None and set(enable)!={'graph'}:raise ValueError('This DataMind distribution contains only the Graph surface')
    return DataPlane(settings or DataSettings())

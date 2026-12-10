"""Official MCP SDK transport over the graph-only DataMind data plane."""
import argparse
from contextlib import asynccontextmanager
import json
import os
import secrets
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .config import DataSettings
from .core.io import setup_logging
from .data_plane import DataPlane

from .capabilities.graph.workflow import MCP_INSTRUCTIONS


def create_server(settings=None,host='127.0.0.1',port=18890,*,manage_plane_lifespan=True):
    settings=settings or DataSettings();plane=DataPlane(settings)
    @asynccontextmanager
    async def lifespan(server):
        try:yield {'data_plane':plane}
        finally:
            if manage_plane_lifespan:await plane.aclose()
    server=FastMCP('datamind-graph',instructions=MCP_INSTRUCTIONS,lifespan=lifespan,
                   host=host,port=port,stateless_http=True,json_response=True)
    async def graph_list_workspaces()->dict[str,Any]:
        return {'workspaces':await plane.call('graph_list_workspaces')}
    async def graph_workspace_info(workspace:str)->dict[str,Any]:
        return await plane.call('graph_workspace_info',{k:v for k,v in locals().items() if k!='plane'})
    async def graph_history(workspace:str)->dict[str,Any]:
        return {'revisions':await plane.call('graph_history',{k:v for k,v in locals().items() if k!='plane'})}
    async def graph_retrieve(workspace:str,question:str,revision:str|None=None,trace_tag:str|None=None)->dict[str,Any]:
        return await plane.call('graph_retrieve',{k:v for k,v in locals().items() if k!='plane'})
    async def graph_answer(workspace:str,question:str,revision:str|None=None,trace_tag:str|None=None)->dict[str,Any]:
        return await plane.call('graph_answer',{k:v for k,v in locals().items() if k!='plane'})
    async def graph_schema(workspace:str,revision:str|None=None)->dict[str,Any]:
        return await plane.call('graph_schema',{k:v for k,v in locals().items() if k!='plane'})
    async def graph_search_entities(workspace:str,query:str,top_k:int=5,revision:str|None=None)->dict[str,Any]:
        return await plane.call('graph_search_entities',{k:v for k,v in locals().items() if k!='plane'})
    async def graph_neighbors(workspace:str,entity:str,direction:str='both',limit:int=100,relation_filter:list[str]|None=None,revision:str|None=None)->dict[str,Any]:
        return await plane.call('graph_neighbors',{k:v for k,v in locals().items() if k!='plane'})
    async def graph_traverse(workspace:str,start:str,max_hops:int=2,max_results:int=100,relation_filter:list[str]|None=None,revision:str|None=None)->dict[str,Any]:
        return await plane.call('graph_traverse',{k:v for k,v in locals().items() if k!='plane'})
    async def graph_build_start(workspace:str,documents:list[dict],expected_revision:str|None=None)->dict[str,Any]:
        return await plane.call('graph_build_start',{k:v for k,v in locals().items() if k!='plane'})
    async def graph_build_status(job_id:str)->dict[str,Any]:
        return await plane.call('graph_build_status',{k:v for k,v in locals().items() if k!='plane'})
    async def graph_ingest_path(workspace:str,path:str,expected_revision:str|None=None)->dict[str,Any]:
        return await plane.call('graph_ingest_path',{k:v for k,v in locals().items() if k!='plane'})
    async def graph_delete_sources(workspace:str,source_ids:list[str],expected_revision:str|None=None)->dict[str,Any]:
        return await plane.call('graph_delete_sources',{k:v for k,v in locals().items() if k!='plane'})
    for name,spec in plane.tools._tools.items():
        fn=locals()[name]
        server.add_tool(fn,name='datamind_'+name,description=spec.description,structured_output=True,
            annotations=ToolAnnotations(readOnlyHint=spec.access.value!='write',
                destructiveHint=name=='graph_delete_sources',openWorldHint=name in {'graph_answer','graph_retrieve','graph_build_start','graph_ingest_path'}))
    server._datamind_plane=plane
    return server

class BearerMiddleware:
    def __init__(self,app,token):self.app=app;self.token=token
    async def __call__(self,scope,receive,send):
        if scope['type']=='http':
            supplied=dict(scope.get('headers',[])).get(b'authorization',b'').decode()
            if not secrets.compare_digest(supplied,'Bearer '+self.token):
                await send({'type':'http.response.start','status':401,'headers':[(b'content-type',b'application/json')]})
                await send({'type':'http.response.body','body':b'{"error":"Unauthorized"}'});return
        await self.app(scope,receive,send)

def main():
    parser=argparse.ArgumentParser(description='DataMind Graph-only MCP: integrated grep-v2')
    parser.add_argument('--transport',choices=['stdio','streamable-http'],default='stdio')
    parser.add_argument('--host',default='127.0.0.1');parser.add_argument('--port',type=int,default=18890)
    parser.add_argument('--read-only',action='store_true')
    args=parser.parse_args();settings=DataSettings(read_only=args.read_only);setup_logging(settings)
    server=create_server(settings,args.host,args.port,manage_plane_lifespan=args.transport=='stdio')
    if args.transport=='stdio':server.run(transport='stdio')
    else:
        token=os.environ.get('DATAMIND_MCP_TOKEN')
        if args.host not in {'127.0.0.1','localhost','::1'} and not token:
            parser.error('A non-loopback MCP bind requires DATAMIND_MCP_TOKEN')
        app=server.streamable_http_app()
        # HTTP requests/sessions share one DataPlane. Close its worker pool only
        # when the HTTP application stops, rather than after each MCP request.
        original_lifespan=app.router.lifespan_context
        @asynccontextmanager
        async def http_lifespan(application):
            try:
                async with original_lifespan(application):yield
            finally:await server._datamind_plane.aclose()
        app.router.lifespan_context=http_lifespan
        if token:app=BearerMiddleware(app,token)
        import uvicorn
        uvicorn.run(app,host=args.host,port=args.port,log_level='info')

if __name__=='__main__':main()

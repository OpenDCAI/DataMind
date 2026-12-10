"""Operator CLI and direct Graph calls share the same implementation as MCP."""
import argparse
import asyncio
import json
from .config import DataSettings
from .core.io import setup_logging
from .data_plane import build_data_plane
from .workspace import Workspace

def main():
    parser=argparse.ArgumentParser(prog='datamind-graph')
    commands=parser.add_subparsers(dest='command',required=True)
    commands.add_parser('info')
    call=commands.add_parser('call');call.add_argument('tool');call.add_argument('--json',default='{}')
    imp=commands.add_parser('import-index');imp.add_argument('--workspace',required=True);imp.add_argument('--snapshot',required=True)
    imp.add_argument('--llm-cache');imp.add_argument('--graph-sha256')
    args=parser.parse_args();settings=DataSettings();setup_logging(settings)
    if args.command=='info':value=settings.public()
    elif args.command=='import-index':value=Workspace(settings,args.workspace).import_index(args.snapshot,args.llm_cache,args.graph_sha256)
    else:
        async def run():
            plane=await build_data_plane(settings)
            try:return await plane.call(args.tool,json.loads(args.json))
            finally:await plane.aclose()
        value=asyncio.run(run())
    print(json.dumps(value,ensure_ascii=False,indent=2,default=str))

if __name__=='__main__':main()

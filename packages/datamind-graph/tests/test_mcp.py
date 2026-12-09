import asyncio
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def test_packaged_graph_build_and_lookup(tmp_path: Path):
    async def exercise_graph():
        server = StdioServerParameters(
            command=sys.executable,
            args=['-m', 'datamind_graph.mcp'],
            env={
                'DATAMIND_DATA_ROOT': str(tmp_path / 'data'),
                'DATAMIND__LOGGING__DIRECTORY': os.environ.get(
                    'DATAMIND__LOGGING__DIRECTORY', str(tmp_path / 'logs')
                ),
                'DATAMIND_GRAPH_API_KEY': '',
            },
        )
        async with stdio_client(server) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                initialized = await session.initialize()
                assert initialized.serverInfo.name == 'datamind-graph'
                tools = {tool.name for tool in (await session.list_tools()).tools}
                assert {'datamind_graph_retrieve', 'datamind_graph_build_start'} <= tools

                async def call(name, arguments):
                    result = await session.call_tool(f'datamind_graph_{name}', arguments)
                    assert not result.isError, result.content
                    return result.structuredContent

                submitted = await call('build_start', {
                    'workspace': 'example',
                    'documents': [{
                        'source_id': 'observatory',
                        'text': 'The Aurora Observatory operates the North Telescope.',
                        'triples': [['Aurora Observatory', 'operates', 'North Telescope']],
                    }],
                })
                async with asyncio.timeout(15):
                    while True:
                        status = await call('build_status', {'job_id': submitted['job_id']})
                        if status['status'] not in {'queued', 'running'}:
                            break
                        await asyncio.sleep(0.05)
                assert status['status'] == 'passed', status
                assert status['result']['stats']['construction_embedding_calls'] == 0
                revision = status['result']['revision']
                info = await call('workspace_info', {'workspace': 'example'})
                assert info['construction_compatible']
                assert info['revision'] == revision
                schema = await call('schema', {'workspace': 'example', 'revision': revision})
                assert schema['result']['relations'] == {'operates': 1}
                neighbors = await call('neighbors', {
                    'workspace': 'example', 'revision': revision, 'entity': 'Aurora Observatory',
                })
                assert len(neighbors['result']) == 1
                assert neighbors['result'][0]['evidence'][0]['source_id'] == 'observatory'

    asyncio.run(exercise_graph())

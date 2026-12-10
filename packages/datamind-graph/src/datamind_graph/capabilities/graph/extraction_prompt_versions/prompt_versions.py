"""Immutable, explicitly selected extraction messages; never changes backend defaults."""
import json
from pathlib import Path
import re

ROOT=Path(__file__).resolve().parent
MARKER=re.compile(r'@@(PASSAGE|NAMED_ENTITY_JSON)@@')


def load_version(version):
    allowed=json.loads((ROOT/'registry.json').read_text())['variants']
    if version not in allowed:raise ValueError('Unknown extraction prompt version: '+version)
    value=json.loads((ROOT/'prompts'/(version+'.json')).read_text())
    if value['id']!=version:raise ValueError('Prompt version identity mismatch')
    return value


def render(version,name,passage,named_entity_json=None):
    key={'ner':'ner','triple_extraction':'triples'}[name]
    values={'PASSAGE':passage,'NAMED_ENTITY_JSON':named_entity_json}
    def substitute(match):
        value=values[match.group(1)]
        if value is None:raise ValueError('Missing template value: '+match.group(1))
        return value
    return [{**message,'content':MARKER.sub(substitute,message['content'])}
            for message in load_version(version)['messages'][key]]


class VersionedManager:
    def __init__(self,version,original):
        load_version(version)
        self.version=version;self.original=original
    def render(self,name,**kwargs):
        if name in {'ner','triple_extraction'}:
            return render(self.version,name,**kwargs)
        return self.original.render(name=name,**kwargs)

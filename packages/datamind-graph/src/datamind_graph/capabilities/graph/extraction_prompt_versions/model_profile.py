"""Resolve a registered extraction prompt and its content fingerprint."""
import hashlib
import json
from .prompt_versions import ROOT,load_version

def profile_for_model(model, version=None):
    mapping=json.loads((ROOT/'model_profiles.json').read_text())
    version = version or mapping['models'].get(str(model).lower(), mapping['default'])
    load_version(version)
    path=ROOT/'prompts'/(version+'.json')
    return {'version':version,'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}

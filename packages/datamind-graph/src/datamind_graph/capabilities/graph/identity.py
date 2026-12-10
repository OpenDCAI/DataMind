"""Construction identities pin packaged algorithms and static tokenizer assets."""
from functools import lru_cache
import hashlib
from pathlib import Path

PIPELINE_VERSION = 'datamind-graph-grep-v2-native-noembed-2'
GRAPH_POLICY = 'source_explicit_grep_alias_v1'

@lru_cache(maxsize=1)
def construction_identity():
    root = Path(__file__).parent
    paths = ['builder.py', 'tokenization.py', '_engine/native_construction.py',
        '_engine/lexical_construction.py', '_engine/grep_graph.py',
        '_engine/preprocessing.py', '_engine/information_extraction/openie_openai.py',
        '_engine/adapters.py', '_engine/extraction_adapter.py', '_engine/utils/misc_utils.py', '_engine/utils/llm_utils.py',
        '_engine/prompts/templates/ner.py', '_engine/prompts/templates/triple_extraction.py',
        'tokenizer_assets/tokenizer.json']
    hashes = {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in paths}
    return dict(version=PIPELINE_VERSION, graph_policy=GRAPH_POLICY,
        algorithm_sha256=hashlib.sha256(repr(sorted(hashes.items())).encode()).hexdigest(),
        tokenizer_sha256=hashes['tokenizer_assets/tokenizer.json'])

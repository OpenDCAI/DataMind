"""The bundled BGE WordPiece tokenizer, bundled without model weights."""
from functools import lru_cache
import hashlib
from pathlib import Path
from tokenizers import Tokenizer

ASSET = Path(__file__).with_name('tokenizer_assets') / 'tokenizer.json'
TOKENIZER_SHA256 = hashlib.sha256(ASSET.read_bytes()).hexdigest()
TOKENIZER_ID = 'bge-large-en-v1.5-wordpiece:' + TOKENIZER_SHA256

@lru_cache(maxsize=1)
def tokenizer():
    return Tokenizer.from_file(str(ASSET))

def cleanup(text):
    # The reference uses PreTrainedTokenizerBase.clean_up_tokenization.
    return (text.replace(' .', '.').replace(' ?', '?').replace(' !', '!')
            .replace(' ,', ',').replace(" ' ", "'").replace(" n't", "n't")
            .replace(" 'm", "'m").replace(" 's", "'s")
            .replace(" 've", "'ve").replace(" 're", "'re"))

def chunk_text(text, settings):
    encoded = tokenizer().encode(text, add_special_tokens=False)
    # Encoding.ids/offsets materialize new Python lists. Read them once so long
    # documents do not copy the complete token stream for every small window.
    ids, offsets = encoded.ids, encoded.offsets
    for start in range(0, len(ids), settings.chunk_tokens - settings.chunk_overlap):
        end = min(start + settings.chunk_tokens, len(ids))
        content = cleanup(tokenizer().decode(ids[start:end], skip_special_tokens=True))
        yield content, offsets[start][0], offsets[end - 1][1]
        if end == len(ids):
            break

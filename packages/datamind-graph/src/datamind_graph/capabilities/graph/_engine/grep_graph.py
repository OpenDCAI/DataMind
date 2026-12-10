"""Text-only stores and raising encoder from the validated zero-vector graph run."""
import logging
import os
from pathlib import Path
import re
import unicodedata
import pandas as pd

class NoEncoder:
    model_id = 'no-encoder-grep-graph'
    embedding_dim = 0
    query_instruction_mode = 'not-applicable'

    def __init__(self, settings=None):
        self.calls = 0

    def batch_encode(self, *args, **kwargs):
        self.calls += 1
        raise AssertionError('Learned embedding is prohibited during lexical construction')

class TextOnlyStore:
    def __init__(self, model, directory, batch_size, namespace, config=None):
        from .utils.misc_utils import compute_mdhash_id
        self.hash = lambda value: compute_mdhash_id(value, prefix=namespace + '-')
        self.namespace = namespace
        self.filename = str(Path(directory) / ('vdb_' + namespace + '.parquet'))
        Path(directory).mkdir(parents=True, exist_ok=True)
        self.rows = {}
        if Path(self.filename).exists():
            table = pd.read_parquet(self.filename)
            assert set(table.columns) == {'hash_id', 'content'}, 'Vector columns are prohibited'
            self.rows = {r['hash_id']: dict(r) for r in table.to_dict('records')}

    def insert_strings(self, texts):
        before = len(self.rows)
        for text in texts:
            key = self.hash(text)
            self.rows.setdefault(key, {'hash_id': key, 'content': text})
        if len(self.rows) != before or not Path(self.filename).exists():
            temporary = self.filename + '.tmp'
            pd.DataFrame(list(self.rows.values()), columns=['hash_id', 'content']).to_parquet(temporary, index=False)
            os.replace(temporary, self.filename)
        logging.info('Text-only %s index: %s labels, encoder calls=0', self.namespace, len(self.rows))

    def get_all_ids(self):
        return list(self.rows)

    def get_hash_id(self, text):
        key = self.hash(text)
        assert key in self.rows
        return key

    def get_all_id_to_rows(self):
        return {key: dict(row) for key, row in self.rows.items()}

    def get_row(self, key):
        return dict(self.rows[key])

    def get_rows(self, keys):
        return {key: dict(self.rows[key]) for key in keys}

    def get_missing_string_hash_ids(self, texts):
        return {self.hash(text): {'hash_id': self.hash(text), 'content': text}
                for text in texts if self.hash(text) not in self.rows}

    def get_embeddings(self, *args, **kwargs):
        raise AssertionError('Vector lookup is prohibited during lexical construction')

    def close(self):
        pass

def words(value):
    value = unicodedata.normalize('NFKC', value).casefold()
    return ' '.join(re.sub(r'[^\w\s]', ' ', value).replace('_', ' ').split())

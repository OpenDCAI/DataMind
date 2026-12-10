"""Adapt a verified hy4 field alias to HippoRAG's OpenIE response contract."""
import json
import threading


class TripleFieldAdapter:
    def __init__(self, llm):
        self.llm = llm
        self.global_config = llm.global_config
        self.normalized_count = 0
        self.normalized_fields = {'entities->named_entities': 0, 'triple_list->triples': 0, 'triple_array->triples': 0}
        self.lock = threading.Lock()

    def infer(self, *args, **kwargs):
        raw, metadata, cache_hit = self.llm.infer(*args, **kwargs)
        try:
            text = raw.strip()
            if text.startswith('```') and text.endswith('```'):
                text = text.split('\n', 1)[1].rsplit('```', 1)[0].strip()
            payload = json.loads(text)
        except (TypeError, json.JSONDecodeError):
            return raw, metadata, cache_hit
        changes = []
        if isinstance(payload, dict) and 'named_entities' not in payload and 'entities' in payload:
            entities = payload['entities']
            if not isinstance(entities, list) or not all(isinstance(value, str) for value in entities):
                raise ValueError('hy4 entities is not a list of entity strings')
            payload['named_entities'] = payload.pop('entities')
            changes.append('entities->named_entities')
        messages = kwargs.get('messages') or (args[0] if args else [])
        is_triples = bool(messages and 'RDF' in messages[0].get('content', ''))
        if is_triples and isinstance(payload, list):
            if not all(isinstance(triple, list) and len(triple) == 3 and
                       all(isinstance(value, str) for value in triple) for triple in payload):
                raise ValueError('hy4 triple array is not a list of three-string triples')
            payload = {'triples': payload}
            changes.append('triple_array->triples')
        if isinstance(payload, dict) and 'triples' not in payload and 'triple_list' in payload:
            triples = payload['triple_list']
            if not isinstance(triples, list) or not all(
                    isinstance(triple, list) and len(triple) == 3 and
                    all(isinstance(value, str) for value in triple) for triple in triples):
                raise ValueError('hy4 triple_list is not a list of three-string triples')
            payload['triples'] = payload.pop('triple_list')
            changes.append('triple_list->triples')
        if changes:
            metadata = {**metadata, 'output_field_normalization': ','.join(changes)}
            with self.lock:
                self.normalized_count += 1
                for change in changes:
                    self.normalized_fields[change] += 1
            return json.dumps(payload, ensure_ascii=False), metadata, cache_hit
        return raw, metadata, cache_hit

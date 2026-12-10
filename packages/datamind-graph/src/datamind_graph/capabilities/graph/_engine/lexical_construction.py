"""Original source-explicit grep alias rule; no similarity vectors."""
import json
from pathlib import Path
import re
import subprocess
import pandas as pd
from .grep_graph import words
from .native_construction import NativeGraphCore

class LexicalGraphCore(NativeGraphCore):
    def add_synonymy_edges(self, query_node_keys=None):
            labels = {words(row['content']): key for key, row in self.entity_embedding_store.get_all_id_to_rows().items()
                      if words(row['content'])}
            passages = self.chunk_embedding_store.get_all_id_to_rows()
            directory = Path(self.global_config.save_dir) / 'lexical_alias_input'
            directory.mkdir(exist_ok=True)
            keys = list(passages)
            path = directory / 'passages.txt'
            path.write_text('\n'.join(passages[key]['content'].replace('\n', ' ') for key in keys) + '\n')
            cues = ['also known as', 'also called', 'known as', 'abbreviated as', 'stands for', 'referred to as']
            result = subprocess.run(['/usr/bin/grep', '-E', '-n', '-i',
                '(' + '|'.join(cues) + r'|\([^)]{1,80}\))', '--', str(path)],
                capture_output=True, text=True, timeout=30, env={'LC_ALL': 'C'})
            assert result.returncode in [0, 1], result.stderr
            candidates = [int(line.split(':', 1)[0]) - 1 for line in result.stdout.splitlines()]
            facts = []
            cue_pattern = re.compile('|'.join(re.escape(cue) for cue in cues), re.I)
            names = sorted(labels, key=lambda s: (-len(s), s))

            def ending(segment):
                segment = words(segment)
                return next((name for name in names if segment == name or segment.endswith(' ' + name)), None)

            def beginning(segment):
                segment = words(segment)
                return next((name for name in names if segment == name or segment.startswith(name + ' ')), None)

            def add(first, second, chunk, rule):
                if not first or not second or first == second or first not in labels or second not in labels:
                    return
                a, b = labels[first], labels[second]
                pairs = [(a, b), (b, a)] if self.graph.is_directed() else [tuple(sorted((a, b)))]
                for pair in pairs:
                    self.node_to_node_stats[pair] = max(self.node_to_node_stats.get(pair, 0.), 1.)
                    self._synonym_edge_scores[pair] = max(self._synonym_edge_scores.get(pair, 0.), 1.)
                facts.append({'subject': first, 'object': second, 'source_chunk': chunk, 'rule': rule})

            stop = {'a', 'an', 'the', 'of', 'and', 'for', 'in', 'on'}

            def is_acronym(full, short):
                pieces = words(full).split()
                compact = ''.join(words(short).split())
                initials = ''.join(w[0] for w in pieces if w not in stop)
                return len(pieces) >= 2 and 2 <= len(compact) <= 12 and compact == initials

            for i in candidates:
                text = passages[keys[i]]['content']
                for match in cue_pattern.finditer(text):
                    add(ending(text[:match.start()]), beginning(text[match.end():]), keys[i], 'explicit_alias_cue')
                for match in re.finditer(r'\(([^)]{1,80})\)', text):
                    left, inside = ending(text[:match.start()]), words(match.group(1))
                    if inside in labels and left:
                        if is_acronym(left, inside) or is_acronym(inside, left):
                            add(left, inside, keys[i], 'source_parenthetical_acronym')
            self.lexical_alias_receipts = facts
            self.graph['construction_policy'] = 'source_explicit_grep_alias_v1'
            self.graph['construction_embedding_calls'] = self.embedding_model.calls
            self.graph['lexical_alias_supports'] = len(facts)
            self.graph['semantic_embedding_synonym_edges'] = 0
            assert self.embedding_model.calls == 0
            target = Path(self.global_config.save_dir) / 'lexical_alias_receipts.json'
            target.write_text(json.dumps({'grep_candidate_passages': len(candidates), 'rules': cues,
                'alias_supports': facts, 'embedding_calls': 0}, ensure_ascii=False, indent=2) + '\n')

    def save_igraph(self):
            assert self.embedding_model.calls == 0
            for store in [self.chunk_embedding_store, self.entity_embedding_store, self.fact_embedding_store]:
                assert set(pd.read_parquet(store.filename).columns) == {'hash_id', 'content'}
            super().save_igraph()
            target = Path(self.working_dir) / 'zero_encoder_receipt.json'
            target.write_text(json.dumps({'construction_policy': 'source_explicit_grep_alias_v1',
                'construction_embedding_calls': self.embedding_model.calls, 'vector_columns': 0,
                'placeholder_vectors': False, 'learned_synonym_edges': 0,
                'native_fact_and_passage_edge_methods': True,
                'lexical_alias_supports': len(getattr(self, 'lexical_alias_receipts', []))}, indent=2) + '\n')

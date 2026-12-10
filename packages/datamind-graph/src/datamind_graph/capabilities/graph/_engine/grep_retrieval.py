"""Read-only HippoRAG graph retrieval with GNU grep instead of online vectors.

The source graph (including its precomputed synonym edges) remains unchanged.
Only hash_id/content columns are read from Parquet. No vector fallback exists.
"""
import ast
from collections import Counter,defaultdict
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import threading
import time

import igraph as ig
import numpy as np
import pandas as pd
from nltk.stem import PorterStemmer

from .HippoRAG import HippoRAG
from .llm.openai_gpt import CacheOpenAI
from .prompts.prompt_template_manager import PromptTemplateManager
from .rerank import DSPyFilter
from .utils.misc_utils import QuerySolution,compute_mdhash_id,text_processing

STOP=set('a an the and or of to for from in on at by with as is are was were be been being do does did has have had can could would should may might must will shall what which who whom whose when where why how according describe explain discuss provide given passage passages supplied context contexts question answer information specific generally'.split())
STEMMER=PorterStemmer()
STOP={STEMMER.stem(w) for w in STOP}
def tokens(text):
    return [STEMMER.stem(t) for t in re.findall(r'[^\W_]+',text.casefold())]
def canonical(text):
    return ' '+' '.join(tokens(text))+' '


class NoEmbedding:
    calls=0
    def batch_encode(self,*args,**kwargs):
        self.calls+=1
        raise AssertionError('Embedding inference is forbidden in grep retrieval')


class TextStore:
    """Explicit projection prevents accidentally loading the embedding column."""
    def __init__(self,path):
        frame=pd.read_parquet(path,columns=['hash_id','content'])
        self.ids=frame.hash_id.tolist();self.texts=frame.content.tolist()
        self.rows={key:{'hash_id':key,'content':text} for key,text in zip(self.ids,self.texts)}
    def get_row(self,key): return self.rows[key]
    def get_rows(self,keys): return {key:self.rows[key] for key in keys}
    def get_all_ids(self): return self.ids


class GrepTextIndex:
    """Fixed-string whole-token grep candidates plus transparent lexical scores."""
    def __init__(self,texts,path):
        self.texts=texts
        self.terms=[tokens(text) for text in texts]
        self.counts=[Counter(row) for row in self.terms]
        self.df=Counter(term for row in self.counts for term in row)
        self.average_length=max(1,sum(map(len,self.terms))/max(1,len(self.terms)))
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        self.path.write_text('\n'.join(' '+' '.join(row)+' ' for row in self.terms)+'\n')
        self.calls=0;self.lock=threading.Lock()

    def score(self,weights,phrases):
        if not weights:return np.zeros(len(self.texts)),0
        patterns=[' '+word+' ' for word in weights]
        result=subprocess.run(['/usr/bin/grep','-F','-n','-f','-','--',str(self.path)],
            input='\n'.join(patterns)+'\n',capture_output=True,text=True,timeout=30,env={'LC_ALL':'C'})
        if result.returncode not in (0,1):raise RuntimeError('grep failed: '+result.stderr)
        with self.lock:self.calls+=1
        indices=[int(line.split(':',1)[0])-1 for line in result.stdout.splitlines()]
        scores=np.zeros(len(self.texts),dtype=float)
        for i in indices:
            counts=self.counts[i]
            value=sum(weight*(1+.2*math.log(counts[word])) for word,weight in weights.items() if word in counts)
            row=' '+' '.join(self.terms[i])+' '
            value+=sum(2*weight for phrase,weight in phrases if ' '+phrase+' ' in row)
            # Mild length adjustment; all parameters are fixed before evaluation.
            scores[i]=value/(.75+.25*len(self.terms[i])/self.average_length)
        if scores.max()>0:scores/=scores.max()
        return scores,len(indices)


class GrepHippoRAG(HippoRAG):
    """Reuse native filtering, PPR and QA with vector-free candidate scoring."""
    def __init__(self,global_config,snapshot,lexical_dir,llm=None):
        self.global_config=global_config
        self.snapshot=Path(snapshot)
        self.embedding_model=NoEmbedding()
        self.chunk_embedding_store=TextStore(self.snapshot/'chunk_embeddings/vdb_chunk.parquet')
        self.entity_embedding_store=TextStore(self.snapshot/'entity_embeddings/vdb_entity.parquet')
        self.fact_embedding_store=TextStore(self.snapshot/'fact_embeddings/vdb_fact.parquet')
        self.graph=ig.Graph.Read_Pickle(str(self.snapshot/'graph.pickle'))
        self.node_name_to_vertex_idx={key:i for i,key in enumerate(self.graph.vs['name'])}
        self.passage_node_keys=self.chunk_embedding_store.ids
        self.entity_node_keys=self.entity_embedding_store.ids
        self.fact_node_keys=self.fact_embedding_store.ids
        self.passage_node_idxs=[self.node_name_to_vertex_idx[k] for k in self.passage_node_keys]
        self.chunk_metadata=json.loads((self.snapshot/'chunk_metadata.json').read_text())
        self.ent_node_to_chunk_ids=defaultdict(set)
        for row in json.loads((self.snapshot/'openie_state.json').read_text())['docs']:
            for triple in row['extracted_triples']:
                for text in [triple[0],triple[2]]:
                    key=compute_mdhash_id(text_processing(text),prefix='entity-')
                    self.ent_node_to_chunk_ids[key].add(row['idx'])
        self.extraction_llm=llm or CacheOpenAI.from_experiment_config(global_config)
        self.qa_llm=self.extraction_llm
        self.prompt_template_manager=PromptTemplateManager()
        self.rerank_filter=DSPyFilter(self)
        self.ppr_time=self.rerank_time=self.all_retrieval_time=0
        self.ready_to_retrieve=True
        self.fact_index=GrepTextIndex(self.fact_embedding_store.texts,Path(lexical_dir)/'facts.txt')
        self.passage_index=GrepTextIndex(self.chunk_embedding_store.texts,Path(lexical_dir)/'passages.txt')
        self.entity_phrases=[(' '.join(tokens(s)),s) for s in self.entity_embedding_store.texts]
        self.aliases=defaultdict(set)
        for fact in self.fact_embedding_store.texts:
            s,p,o=ast.literal_eval(fact)
            if any(marker in p for marker in ['also known','abbreviat','stands for','nickname','also called','referred to as','alias']):
                a,b=' '.join(tokens(s)),' '.join(tokens(o))
                if a and b and len(a.split())<=10 and len(b.split())<=10:
                    self.aliases[a].add(b);self.aliases[b].add(a)
        self._queries={};self._query_lock=threading.Lock();self._ppr_lock=threading.RLock()
        self.query_to_embedding={'triple':{},'passage':{}}
        self._prior=None

    def prepare_query(self,query):
        with self._query_lock:
            if query in self._queries:return self._queries[query]
            original={w for w in set(tokens(query))-STOP if self.fact_index.df[w]+self.passage_index.df[w]>0}
            n=len(self.fact_index.texts)+len(self.passage_index.texts)
            def idf(w):return math.log(1+n/(1+self.fact_index.df[w]+self.passage_index.df[w]))
            original=sorted(original,key=lambda w:(-idf(w),w))[:16]
            weights={w:idf(w) for w in original}
            q=canonical(query);phrases=[]
            for phrase,_ in self.entity_phrases:
                if phrase and len(phrase.split())<=10 and ' '+phrase+' ' in q and any(w in weights for w in phrase.split()):
                    phrases.append((phrase,sum(weights.get(w,0) for w in phrase.split())))
                    for alias in self.aliases.get(phrase,()):
                        for word in alias.split():
                            if word not in STOP:weights.setdefault(word,.4*idf(word))
            fs,fh=self.fact_index.score(weights,phrases)
            ps,ph=self.passage_index.score(weights,phrases)
            value={'fact_scores':fs,'passage_scores':ps,'fact_candidates':fh,'passage_candidates':ph,
                   'terms':weights,'matched_phrases':[p for p,_ in phrases]}
            self._queries[query]=value
            return value

    def get_query_embeddings(self,queries):
        for q in queries:self.prepare_query(q if isinstance(q,str) else q.question)
    def get_fact_scores(self,query):return self.prepare_query(query)['fact_scores']
    def dense_passage_retrieval(self,query):
        values=self.prepare_query(query)['passage_scores']
        if not np.any(values>0):
            if self._prior is None:
                reset=np.zeros(self.graph.vcount());reset[self.passage_node_idxs]=1
                self._prior=self.run_ppr(reset,damping=self.global_config.damping)
            return self._prior
        ids=np.lexsort((np.arange(len(values)),-values))
        return ids,values[ids]

    def rerank_facts(self,query,scores):
        ids=np.flatnonzero(scores>0)
        if len(ids)==0:return [],[],{'facts_before_rerank':[],'facts_after_rerank':[]}
        ids=ids[np.argsort(-scores[ids],kind='stable')][:self.global_config.linking_top_k].tolist()
        facts=[ast.literal_eval(self.fact_embedding_store.get_row(self.fact_node_keys[i])['content']) for i in ids]
        chosen,filtered,_=self.rerank_filter(query,facts,ids,len_after_rerank=self.global_config.linking_top_k)
        return chosen,filtered,{'facts_before_rerank':facts,'facts_after_rerank':filtered}

    def solution_after_filter(self,query,scores,indices,facts):
        with self._ppr_lock:
            if facts:
                ids,values=self.graph_search_with_fact_entities(query,self.global_config.linking_top_k,
                    scores,facts,indices,self.global_config.passage_node_weight)
            else:ids,values=self.dense_passage_retrieval(query)
            result=self._build_retrieval_result(query,ids,values,self.global_config.retrieval_top_k,facts)
        return QuerySolution(question=query,docs=result.docs,doc_scores=result.scores,
                             doc_metadata=result.doc_metadata,graph_seeds=result.graph_seeds)

    def prepare_retrieval_objects(self):self.ready_to_retrieve=True
    def index(self,*args,**kwargs):raise RuntimeError('Retrieval is read-only. Build a new revision with the Graph builder.')
    def delete(self,*args,**kwargs):raise RuntimeError('Source graph is read-only')
    def close(self):
        client=getattr(getattr(self,'extraction_llm',None),'openai_client',None)
        if client:client.close()

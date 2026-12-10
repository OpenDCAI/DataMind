"""Native construction methods retained from the independently rebuilt grep-v2 run.

The constructor and state adapters only connect DataMind staging/provenance to
these unchanged methods. No model factory or vector store is reachable.
"""
import json
import logging
import os
from pathlib import Path
from typing import List, Union, Tuple, Dict
import igraph as ig
from filelock import FileLock
from tqdm import tqdm
from .preprocessing import TextPreprocessor
from .utils.misc_utils import (Chunk, compute_mdhash_id, ensure_list_input,
    text_processing, reformat_openie_results, extract_entity_nodes, flatten_facts)
from .grep_graph import NoEncoder, TextOnlyStore
logger = logging.getLogger(__name__)
# Native augment_graph prints a summary. Bind only this module's print name
# to logging so construction cannot corrupt the MCP STDIO protocol.
def print(*values, **kwargs):
    logger.info(' '.join(map(str, values)))
class StateConsistencyError(RuntimeError): pass

class NativeGraphCore:
    def __init__(self, config, destination, prepared_openie):
        self.global_config = config
        self.working_dir = str(destination)
        self.embedding_model = NoEncoder()
        self.text_preprocessor = TextPreprocessor()
        self.graph = ig.Graph(directed=config.is_directed_graph)
        self.graph.es['weight'] = []
        self._graph_state_available = False
        self._graph_edge_schema_available = True
        self._graph_pickle_filename = str(Path(destination) / 'graph.pickle')
        self.openie_state_path = str(Path(destination) / 'openie_state.json')
        self.chunk_metadata_path = str(Path(destination) / 'chunk_metadata.json')
        self.chunk_metadata = {}
        self.chunk_embedding_store = TextOnlyStore(self.embedding_model, Path(destination) / 'chunk_embeddings', 32, 'chunk')
        self.entity_embedding_store = TextOnlyStore(self.embedding_model, Path(destination) / 'entity_embeddings', 32, 'entity')
        self.fact_embedding_store = TextOnlyStore(self.embedding_model, Path(destination) / 'fact_embeddings', 32, 'fact')
        self._prepared_openie = prepared_openie

    def _save_chunk_metadata(self):
        Path(self.chunk_metadata_path).write_text(json.dumps(self.chunk_metadata, ensure_ascii=False, indent=2) + '\n')

    def load_existing_openie(self, chunk_keys, force_reextract=False):
        # Extraction has just run in prepare_source, or is a provenance-matched
        # checkpoint from this workspace. No foreign index is accepted here.
        if force_reextract or set(chunk_keys) != set(self._prepared_openie):
            raise StateConsistencyError('Prepared extraction does not cover the exact source chunks')
        return [self._prepared_openie[key] for key in chunk_keys], set()

    def _save_openie_state(self, rows):
        Path(self.openie_state_path).write_text(json.dumps({'docs': rows}, ensure_ascii=False, indent=2) + '\n')

    def _preprocess_docs(self, docs: List[Union[str, Chunk]]) -> List[Chunk]:
        chunks = self.text_preprocessor.preprocess(docs)
        if not all(isinstance(chunk, Chunk) for chunk in chunks):
            raise TypeError("Text preprocessors must return a list of Chunk instances.")
        return chunks

    def index(self, docs: List[Union[str, Chunk]]):
        """
        Indexes the given documents based on the HippoRAG 2 framework which generates an OpenIE knowledge graph
        based on the given documents and encodes passages, entities and facts separately for later retrieval.

        Parameters:
            docs : List[str]
                A list of documents to be indexed.
        """

        ensure_list_input(docs, "docs")
        if not self._graph_edge_schema_available:
            raise StateConsistencyError("This graph predates source-aware edges. Rebuild with force_index_from_scratch=True before indexing more documents.")
        if self.global_config.force_openie_from_scratch and (
            self.entity_embedding_store.get_all_ids() or self.fact_embedding_store.get_all_ids() or self.graph.vcount() > 0
        ):
            raise StateConsistencyError("force_openie_from_scratch cannot replace OpenIE after entity/fact or graph state exists. Disable the flag to reuse the current OpenIE state, or use a fresh save_dir for a full re-extraction.")
        if not self._graph_state_available and self.chunk_embedding_store.get_all_ids() and not (
            self.global_config.force_index_from_scratch or self.global_config.force_openie_from_scratch
        ):
            raise StateConsistencyError("Graph state is missing while embedding stores are non-empty. Set force_index_from_scratch=True to authorize an explicit graph rebuild.")
        self.ready_to_retrieve = False
        logger.info(f"Indexing Documents")

        logger.info(f"Performing OpenIE")

        processed_chunks = self._preprocess_docs(docs)
        chunk_texts = [chunk.content for chunk in processed_chunks]

        if self.global_config.openie_mode == 'offline':
            self.pre_openie(processed_chunks)

        self.chunk_embedding_store.insert_strings(chunk_texts)
        for chunk in processed_chunks:
            chunk_id = self.chunk_embedding_store.get_hash_id(chunk.content)
            metadata = dict(chunk.metadata)
            if chunk.source_id is not None:
                metadata["source_id"] = chunk.source_id
            previous_metadata = self.chunk_metadata.get(chunk_id)
            if previous_metadata is not None and previous_metadata != metadata:
                logger.warning(f"Replacing metadata for duplicate chunk {chunk_id}.")
            self.chunk_metadata[chunk_id] = metadata
        self._save_chunk_metadata()
        chunk_to_rows = self.chunk_embedding_store.get_all_id_to_rows()

        all_openie_info, chunk_keys_to_process = self.load_existing_openie(
            chunk_to_rows.keys(), force_reextract=self.global_config.force_openie_from_scratch)
        new_openie_rows = {k : chunk_to_rows[k] for k in chunk_keys_to_process}

        if len(chunk_keys_to_process) > 0:
            new_ner_results_dict, new_triple_results_dict = self.openie.batch_openie(new_openie_rows)
            self.merge_openie_results(all_openie_info, new_openie_rows, new_ner_results_dict, new_triple_results_dict)

        self._openie_info = all_openie_info
        self._save_openie_state(all_openie_info)

        ner_results_dict, triple_results_dict = reformat_openie_results(all_openie_info)

        if not len(chunk_to_rows) == len(ner_results_dict) == len(triple_results_dict):
            raise StateConsistencyError(f"OpenIE/chunk count mismatch: chunks={len(chunk_to_rows)}, NER={len(ner_results_dict)}, triples={len(triple_results_dict)}.")

        # prepare data_store
        chunk_ids = list(chunk_to_rows.keys())

        chunk_triples = [[text_processing(t) for t in triple_results_dict[chunk_id].triples] for chunk_id in chunk_ids]
        entity_nodes, chunk_triple_entities = extract_entity_nodes(chunk_triples)
        facts = flatten_facts(chunk_triples)

        new_entity_ids = list(self.entity_embedding_store.get_missing_string_hash_ids(entity_nodes))
        logger.info(f"Encoding Entities")
        self.entity_embedding_store.insert_strings(entity_nodes)

        logger.info(f"Encoding Facts")
        self.fact_embedding_store.insert_strings([str(fact) for fact in facts])

        logger.info(f"Constructing Graph")

        self.node_to_node_stats = {}
        self.ent_node_to_chunk_ids = {}
        self._fact_edge_source_counts = {}
        self._passage_edge_sources = {}
        self._synonym_edge_scores = {}

        self.add_fact_edges(chunk_ids, chunk_triples)
        num_new_chunks = self.add_passage_edges(chunk_ids, chunk_triple_entities)

        if num_new_chunks > 0:
            logger.info(f"Found {num_new_chunks} new chunks to save into graph.")
            self._pending_synonymy_entity_ids = new_entity_ids if self._graph_state_available else None
            self.add_synonymy_edges()

            self.augment_graph()
            self.save_igraph()

        self.ready_to_retrieve = False

    def add_fact_edges(self, chunk_ids: List[str], chunk_triples: List[Tuple]):
        """
        Adds fact edges from given triples to the graph.

        The method processes chunks of triples, computes unique identifiers
        for entities and relations, and updates various internal statistics
        to build and maintain the graph structure. Entities are uniquely
        identified and linked based on their relationships.

        Parameters:
            chunk_ids: List[str]
                A list of unique identifiers for the chunks being processed.
            chunk_triples: List[Tuple]
                A list of tuples representing triples to process. Each triple
                consists of a subject, predicate, and object.

        Raises:
            Does not explicitly raise exceptions within the provided function logic.
        """

        if not hasattr(self, "_fact_edge_source_counts"):
            self._fact_edge_source_counts = {}
        if "name" in self.graph.vs.attribute_names():
            current_graph_nodes = set(self.graph.vs["name"])
        else:
            current_graph_nodes = set()

        logger.info(f"Adding OpenIE triples to graph.")

        for chunk_key, triples in tqdm(zip(chunk_ids, chunk_triples)):
            entities_in_chunk = set()

            for triple in triples:
                triple = tuple(triple)

                node_key = compute_mdhash_id(content=triple[0], prefix=("entity-"))
                node_2_key = compute_mdhash_id(content=triple[2], prefix=("entity-"))

                entities_in_chunk.add(node_key)
                entities_in_chunk.add(node_2_key)

                if chunk_key not in current_graph_nodes:
                    fact_edges = ((node_key, node_2_key), (node_2_key, node_key)) if self.graph.is_directed() else (tuple(sorted((node_key, node_2_key))),)
                    for fact_edge in fact_edges:
                        self.node_to_node_stats[fact_edge] = self.node_to_node_stats.get(fact_edge, 0.0) + 1
                        source_counts = self._fact_edge_source_counts.setdefault(fact_edge, {})
                        source_counts[chunk_key] = source_counts.get(chunk_key, 0) + 1

            for node in entities_in_chunk:
                self.ent_node_to_chunk_ids[node] = self.ent_node_to_chunk_ids.get(node, set()).union({chunk_key})

    def add_passage_edges(self, chunk_ids: List[str], chunk_triple_entities: List[List[str]]):
        """
        Adds edges connecting passage nodes to phrase nodes in the graph.

        This method is responsible for iterating through a list of chunk identifiers
        and their corresponding triple entities. It calculates and adds new edges
        between the passage nodes (defined by the chunk identifiers) and the phrase
        nodes (defined by the computed unique hash IDs of triple entities). The method
        also updates the node-to-node statistics map and keeps count of newly added
        passage nodes.

        Parameters:
            chunk_ids : List[str]
                A list of identifiers representing passage nodes in the graph.
            chunk_triple_entities : List[List[str]]
                A list of lists where each sublist contains entities (strings) associated
                with the corresponding chunk in the chunk_ids list.

        Returns:
            int
                The number of new passage nodes added to the graph.
        """

        if not hasattr(self, "_passage_edge_sources"):
            self._passage_edge_sources = {}
        if "name" in self.graph.vs.attribute_names():
            current_graph_nodes = set(self.graph.vs["name"])
        else:
            current_graph_nodes = set()

        num_new_chunks = 0

        logger.info(f"Connecting passage nodes to phrase nodes.")

        for idx, chunk_key in tqdm(enumerate(chunk_ids)):

            if chunk_key not in current_graph_nodes:
                for chunk_ent in chunk_triple_entities[idx]:
                    node_key = compute_mdhash_id(chunk_ent, prefix="entity-")

                    passage_edge = (chunk_key, node_key)
                    self.node_to_node_stats[passage_edge] = 1.0
                    self._passage_edge_sources[passage_edge] = chunk_key

                num_new_chunks += 1

        return num_new_chunks

    def augment_graph(self):
        """
        Provides utility functions to augment a graph by adding new nodes and edges.
        It ensures that the graph structure is extended to include additional components,
        and logs the completion status along with printing the updated graph information.
        """

        self.add_new_nodes()
        self.add_new_edges()

        logger.info(f"Graph construction completed!")
        print(self.get_graph_info())

    def add_new_nodes(self):
        """
        Adds new nodes to the graph from entity and passage embedding stores based on their attributes.

        This method identifies and adds new nodes to the graph by comparing existing nodes
        in the graph and nodes retrieved from the entity embedding store and the passage
        embedding store. The method checks attributes and ensures no duplicates are added.
        New nodes are prepared and added in bulk to optimize graph updates.
        """

        existing_nodes = {v["name"]: v for v in self.graph.vs if "name" in v.attributes()}

        entity_to_row = self.entity_embedding_store.get_all_id_to_rows()
        passage_to_row = self.chunk_embedding_store.get_all_id_to_rows()

        node_to_rows = entity_to_row
        node_to_rows.update(passage_to_row)

        new_nodes = {}
        for node_id, node in node_to_rows.items():
            node['name'] = node_id
            if node_id not in existing_nodes:
                for k, v in node.items():
                    if k not in new_nodes:
                        new_nodes[k] = []
                    new_nodes[k].append(v)

        if len(new_nodes) > 0:
            self.graph.add_vertices(n=len(next(iter(new_nodes.values()))), attributes=new_nodes)

    def add_new_edges(self):
        """
        Merge typed edge contributions into the graph without creating parallel copies.

        `node_to_node_stats` only contains contributions from the current indexing pass.
        Existing fact sources and synonym scores therefore have to be merged by their
        logical `(source_key, target_key)` identity to make incremental and one-shot
        indexing produce the same weighted graph. Undirected edges use a canonical key
        so reverse entries cannot become parallel physical edges.
        """
        attribute_names = ("weight", "edge_kind", "fact_source_counts", "synonym_score", "passage_source", "source_key", "target_key")

        def logical_key(source_key, target_key):
            return (source_key, target_key) if self.graph.is_directed() else tuple(sorted((source_key, target_key)))

        def compose_metadata(source_key, target_key, fact_source_counts=None, synonym_score=0.0, passage_source=None):
            if fact_source_counts is None:
                fact_source_counts = {}
            if not isinstance(fact_source_counts, dict):
                raise StateConsistencyError(f"Invalid fact provenance for graph edge {source_key} -> {target_key}.")
            normalized_counts = {}
            for source, count in fact_source_counts.items():
                if not isinstance(source, str) or not isinstance(count, int) or isinstance(count, bool) or count < 1:
                    raise StateConsistencyError(f"Invalid fact source count for graph edge {source_key} -> {target_key}.")
                normalized_counts[source] = count
            synonym_score = float(synonym_score or 0.0)
            if synonym_score < 0:
                raise StateConsistencyError(f"Invalid synonym score for graph edge {source_key} -> {target_key}.")
            edge_kinds = []
            if normalized_counts:
                edge_kinds.append("fact")
            if passage_source is not None:
                edge_kinds.append("passage")
            if synonym_score > 0:
                edge_kinds.append("synonym")
            if not edge_kinds:
                raise StateConsistencyError(f"Graph edge {source_key} -> {target_key} has no typed contribution.")
            return {
                "weight": max(float(sum(normalized_counts.values())), 1.0 if passage_source is not None else 0.0, synonym_score),
                "edge_kind": "+".join(edge_kinds),
                "fact_source_counts": normalized_counts,
                "synonym_score": synonym_score,
                "passage_source": passage_source,
                "source_key": source_key,
                "target_key": target_key,
            }

        def merge_metadata(left, right):
            merged_counts = dict(left["fact_source_counts"])
            for source, count in right["fact_source_counts"].items():
                merged_counts[source] = max(merged_counts.get(source, 0), count)
            left_passage = left["passage_source"]
            right_passage = right["passage_source"]
            if left_passage is not None and right_passage is not None and left_passage != right_passage:
                raise StateConsistencyError(f"Conflicting passage provenance for graph edge {left['source_key']} -> {left['target_key']}.")
            return compose_metadata(
                left["source_key"],
                left["target_key"],
                merged_counts,
                max(left["synonym_score"], right["synonym_score"]),
                left_passage if left_passage is not None else right_passage,
            )

        current_node_ids = set(self.graph.vs["name"])
        pending_metadata = {}
        for edge in self.node_to_node_stats:
            if edge[0] == edge[1]:
                continue
            if edge[0] not in current_node_ids or edge[1] not in current_node_ids:
                logger.warning(f"Edge {edge[0]} -> {edge[1]} is not valid.")
                continue
            canonical_edge = logical_key(edge[0], edge[1])
            metadata = compose_metadata(
                canonical_edge[0],
                canonical_edge[1],
                dict(getattr(self, "_fact_edge_source_counts", {}).get(edge, {})),
                getattr(self, "_synonym_edge_scores", {}).get(edge, 0.0),
                getattr(self, "_passage_edge_sources", {}).get(edge),
            )
            pending_metadata[canonical_edge] = merge_metadata(pending_metadata[canonical_edge], metadata) if canonical_edge in pending_metadata else metadata

        existing_edges = {}
        duplicate_edge_indices = []
        required_existing_attributes = set(attribute_names).difference({"weight", "edge_kind"})
        for graph_edge in self.graph.es:
            if not required_existing_attributes.issubset(graph_edge.attributes()):
                raise StateConsistencyError("The graph is missing source-aware edge metadata. Rebuild with force_index_from_scratch=True.")
            source_key = graph_edge["source_key"]
            target_key = graph_edge["target_key"]
            if not isinstance(source_key, str) or not isinstance(target_key, str):
                raise StateConsistencyError("Graph edge source_key and target_key must be strings.")
            physical_edge = (self.graph.vs[graph_edge.source]["name"], self.graph.vs[graph_edge.target]["name"])
            endpoints_match = physical_edge == (source_key, target_key) if self.graph.is_directed() else set(physical_edge) == {source_key, target_key}
            if not endpoints_match:
                raise StateConsistencyError(f"Graph edge metadata {source_key} -> {target_key} does not match its physical endpoints {physical_edge}.")
            canonical_edge = logical_key(source_key, target_key)
            metadata = compose_metadata(
                canonical_edge[0],
                canonical_edge[1],
                graph_edge["fact_source_counts"],
                graph_edge["synonym_score"],
                graph_edge["passage_source"],
            )
            if canonical_edge in existing_edges:
                canonical_index, canonical_metadata = existing_edges[canonical_edge]
                existing_edges[canonical_edge] = (canonical_index, merge_metadata(canonical_metadata, metadata))
                duplicate_edge_indices.append(graph_edge.index)
            else:
                existing_edges[canonical_edge] = (graph_edge.index, metadata)

        new_edges = []
        new_metadata = []
        for logical_edge, metadata in pending_metadata.items():
            if logical_edge in existing_edges:
                canonical_index, existing_metadata = existing_edges[logical_edge]
                existing_edges[logical_edge] = (canonical_index, merge_metadata(existing_metadata, metadata))
            else:
                new_edges.append(logical_edge)
                new_metadata.append(metadata)

        for edge_index, metadata in existing_edges.values():
            for attribute_name in attribute_names:
                self.graph.es[edge_index][attribute_name] = metadata[attribute_name]
        if duplicate_edge_indices:
            self.graph.delete_edges(duplicate_edge_indices)
        if new_edges:
            self.graph.add_edges(new_edges, attributes={name: [metadata[name] for metadata in new_metadata] for name in attribute_names})

    def save_igraph(self):
        logger.info(
            f"Writing graph with {len(self.graph.vs())} nodes, {len(self.graph.es())} edges"
        )
        if self._graph_edge_schema_available:
            self.graph["hipporag_edge_schema"] = 1
        temporary_path = self._graph_pickle_filename + ".tmp"
        with FileLock(self._graph_pickle_filename + ".lock"):
            try:
                self.graph.write_pickle(temporary_path)
                os.replace(temporary_path, self._graph_pickle_filename)
            finally:
                if os.path.exists(temporary_path):
                    os.unlink(temporary_path)
        self._graph_state_available = True
        logger.info(f"Saving graph completed!")

    def get_graph_info(self) -> Dict:
        """
        Obtains detailed information about the graph such as the number of nodes,
        triples, and their classifications.

        This method calculates various statistics about the graph based on the
        stores and node-to-node relationships, including counts of phrase and
        passage nodes, total nodes, extracted triples, triples involving passage
        nodes, synonymy triples, and total triples.

        Returns:
            Dict
                A dictionary containing the following keys and their respective values:
                - num_phrase_nodes: The number of unique phrase nodes.
                - num_passage_nodes: The number of unique passage nodes.
                - num_total_nodes: The total number of nodes (sum of phrase and passage nodes).
                - num_extracted_triples: The number of unique extracted triples.
                - num_triples_with_passage_node: The number of triples involving at least one
                  passage node.
                - num_synonymy_triples: The number of synonymy triples (distinct from extracted
                  triples and those with passage nodes).
                - num_total_triples: The total number of triples.
        """
        graph_info = {}

        # get # of phrase nodes
        phrase_nodes_keys = self.entity_embedding_store.get_all_ids()
        graph_info["num_phrase_nodes"] = len(set(phrase_nodes_keys))

        # get # of passage nodes
        passage_nodes_keys = self.chunk_embedding_store.get_all_ids()
        graph_info["num_passage_nodes"] = len(set(passage_nodes_keys))

        # get # of total nodes
        graph_info["num_total_nodes"] = graph_info["num_phrase_nodes"] + graph_info["num_passage_nodes"]

        # get # of extracted triples
        graph_info["num_extracted_triples"] = len(self.fact_embedding_store.get_all_ids())

        passage_nodes_set = set(passage_nodes_keys)
        vertex_names = self.graph.vs["name"] if self.graph.vcount() and "name" in self.graph.vs.attribute_names() else []
        num_triples_with_passage_node = sum(1 for edge in self.graph.es if vertex_names[edge.source] in passage_nodes_set or vertex_names[edge.target] in passage_nodes_set)
        graph_info['num_triples_with_passage_node'] = num_triples_with_passage_node

        if "synonym_score" in self.graph.es.attribute_names():
            graph_info['num_synonymy_triples'] = sum(1 for edge in self.graph.es if float(edge["synonym_score"] or 0.0) > 0)
        else:
            graph_info['num_synonymy_triples'] = None

        # get # of total triples
        graph_info["num_total_triples"] = self.graph.ecount()

        return graph_info

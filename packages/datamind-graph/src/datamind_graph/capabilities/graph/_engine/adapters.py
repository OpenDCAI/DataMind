"""Validated extraction/filter/QA delivery adapters, embedded in Graph."""
import ast,json,re,threading,time
from .extraction_adapter import TripleFieldAdapter
def parse_judge_json(raw):
    """Remove observed transport wrappers without changing JSON field values."""
    text = raw.strip()
    wrapped = text.startswith('<escape>') and text.endswith('</escape>')
    if wrapped:
        text = text[len('<escape>'):-len('</escape>')].strip()
    if text.startswith('```') and text.endswith('```'):
        text = text.split('\n', 1)[1].rsplit('```', 1)[0].strip()
    try:
        return json.loads(text), text != raw.strip()
    except json.JSONDecodeError:
        if not wrapped:
            raise
    # This gateway sometimes emits literal whitespace escapes outside JSON
    # strings and Python-style escaped apostrophes inside them. Preserve all
    # standard JSON escapes and Unicode; do not use blanket unicode_escape.
    output, in_string, i = [], False, 0
    whitespace = {'n': '\n', 'r': '\r', 't': '\t'}
    while i < len(text):
        char = text[i]
        if char == '\\' and i + 1 < len(text):
            following = text[i + 1]
            if not in_string and following in whitespace:
                output.append(whitespace[following])
                i += 2
                continue
            if in_string and following == "'":
                output.append("'")
                i += 2
                continue
            if in_string:
                output.append(text[i:i + 2])
                i += 2
                continue
        if char == '"':
            in_string = not in_string
        output.append(char)
        i += 1
    return json.loads(''.join(output)), True

class StrictExtraction:
    """Retry malformed extraction with a distinct explicit-format request."""
    def __init__(self, llm):
        self.llm = llm
        self.global_config = llm.global_config
        self.adapter = TripleFieldAdapter(llm)

    def infer(self, messages=None, **kwargs):
        messages = [dict(message) for message in messages]
        triple = 'RDF' in messages[0].get('content', '')
        field = 'triples' if triple else 'named_entities'
        errors = []
        previous_raw = None
        for attempt in range(3):
            request = [dict(message) for message in messages]
            options = dict(kwargs)
            if attempt:
                schema = '{"triples": [["subject", "predicate", "object"]]}' if triple else '{"named_entities": ["entity"]}'
                shape_instruction = ('Each triple MUST contain exactly THREE strings: subject, predicate, object. '
                    'Express a complete relation in the predicate; never split one triple into four items. '
                    if triple else 'Each named entity MUST be a string. ')
                instruction = ('Return ONLY a JSON object with exactly this structure: ' + schema + '. ' +
                    shape_instruction +
                    'Use an empty list only if the passage contains no extractable information. '
                    'No Markdown or additional text.')
                request[0]['content'] += '\n' + instruction
                if previous_raw:
                    request.extend([{'role': 'assistant', 'content': previous_raw},
                        {'role': 'user', 'content': f'Correction attempt {attempt}. Your previous output failed validation: ' + errors[-1] +
                         '. Regenerate the complete extraction from the passage, correcting the structure. ' + instruction}])
                options['max_new_tokens'] = max(options.get('max_new_tokens', 2048), 8192)
                if attempt >= 2 and previous_raw:
                    repair_system = ('Repair the structure of extraction JSON. Return only ' + schema +
                        '. Preserve the information in the draft without inventing facts. '
                        'Every triple must have exactly three strings. For an intransitive action, '
                        'rewrite ["A", "went out"] as ["A", "performed action", "went out"]. '
                        'Rewrite ["A", "calls", "B", "C"] as ["A", "calls B by the name", "C"]. '
                        'Express boolean or numeric values as natural-language strings. '
                        'Correct every listed invalid entry and preserve the remaining valid entries. '
                        'Do not emit two-item actions, four-item relations, booleans or numbers.')
                    request = [{'role':'system','content':repair_system},
                        {'role':'user','content':f'Structure repair attempt {attempt}. Validation error: ' +
                         errors[-1] + '\nOriginal source request:\n' + messages[-1]['content'] +
                         '\nDraft JSON to repair:\n' + previous_raw}]
            try:
                raw, metadata, hit = self.llm.infer(messages=request, **options)
                previous_raw = raw
                if metadata.get('finish_reason') != 'stop':
                    raise ValueError('Extraction was truncated')
                payload, _ = parse_judge_json(raw)
                if isinstance(payload, list):
                    payload = {field: payload}
                if isinstance(payload, dict) and field not in payload:
                    alias = 'triple_list' if triple else 'entities'
                    if alias in payload:
                        payload[field] = payload[alias]
                values = payload.get(field) if isinstance(payload, dict) else None
                if not isinstance(values, list):
                    raise ValueError('Extraction is missing ' + field)
                if triple:
                    invalid = [(i,value) for i,value in enumerate(values) if not
                        (isinstance(value,list) and len(value)==3 and all(isinstance(item,str) for item in value))]
                    valid = not invalid
                    if attempt == 2 and invalid:
                        # Authorized terminal policy: salvage a nonempty valid subset
                        # only from the last complete, parseable JSON response.
                        kept = [value for value in values if isinstance(value, list)
                                and len(value) == 3 and all(isinstance(item, str) for item in value)]
                        if kept:
                            return json.dumps({field: kept}, ensure_ascii=False), {
                                **metadata, 'format_retry': attempt,
                                'partial_extraction': True,
                                'partial_extraction_policy': 'final-json-valid-triples-v1',
                                'format_previous_errors': list(errors),
                                'kept_triples_count': len(kept),
                                'dropped_triples_count': len(invalid),
                                'dropped_triples': [{'index': i, 'value': value} for i, value in invalid]}, hit
                else:
                    valid = all(isinstance(value, str) for value in values)
                if not valid:
                    detail = json.dumps(invalid[:8],ensure_ascii=False) if triple else 'Entity list contains non-string values'
                    raise ValueError('Invalid extraction entries (index, value): ' + detail)
                return json.dumps({field: values}, ensure_ascii=False), {**metadata, 'format_retry': attempt}, hit
            except Exception as error:
                errors.append(str(error))
                if attempt == 2:
                    raise RuntimeError('Extraction failed after format retries: ' + '; '.join(errors)) from None
                time.sleep(1)

class StrictRerankLLM:
    def __init__(self, llm):
        self.llm = llm
        self.state = threading.local()

    def infer(self, messages, **kwargs):
        self.state.error = None
        last_error = None
        for attempt in range(3):
            request = [dict(message) for message in messages]
            options = dict(kwargs)
            if attempt:
                request[0]['content'] += f'\nCorrection attempt {attempt}. Return only [[ ## fact_after_filter ## ]] followed by ' + '{"fact": [["subject", "predicate", "object"]]} and [[ ## completed ## ]]. Use {"fact": []} when no fact is relevant.'
                options['max_new_tokens'] = 2048
            try:
                raw, metadata, hit = self.llm.infer(messages=request, **options)
                if metadata.get('finish_reason') != 'stop':
                    raise ValueError('Rerank output truncated')
                header = '[[ ## fact_after_filter ## ]]'
                body = raw.split(header, 1)[1] if header in raw else raw
                body = re.split(r'\[\[ ## \w+ ## \]\]', body, maxsplit=1)[0].strip()
                try:
                    value, _ = parse_judge_json(body)
                except Exception:
                    value = ast.literal_eval(body)
                facts = value.get('fact') if isinstance(value, dict) else None
                if not isinstance(facts, list) or not all(isinstance(fact, (list, tuple)) and len(fact) == 3
                        and all(isinstance(item, str) for item in fact) for fact in facts):
                    raise ValueError('Rerank did not return a valid fact list')
                raw = header + '\n' + json.dumps({'fact': facts}) + '\n[[ ## completed ## ]]'
                # Preserve native candidate matching after validating the transport format.
                return raw, metadata, hit
            except Exception as error:
                last_error = error
        self.state.error = 'Rerank protocol failed: ' + str(last_error)
        raise RuntimeError(self.state.error)

class StrictNativeFilter:
    """Propagate provider failures that the native filter otherwise suppresses."""
    def __init__(self, native, adapter):
        self.native, self.adapter = native, adapter

    def __call__(self, *args, **kwargs):
        self.adapter.state.error = None
        result = self.native(*args, **kwargs)
        if self.adapter.state.error:
            raise RuntimeError(self.adapter.state.error)
        return result

"""Bound QA output and reject unfinished responses."""

CONTRACT = ('Return a final answer with the prefix Answer:. Use only the supplied passages. '
            'If they do not establish the answer, state that directly. '
            'Use at most two short sentences of evidence summary before the final answer; '
            'do not produce an extended reasoning transcript. '
            'For summaries and creative requests, keep the final answer within 350 words.')


class QAOutputAdapter:
    def __init__(self, llm, max_tokens=4096):
        self.llm = llm
        self.max_tokens = max_tokens

    def infer(self, messages, **kwargs):
        messages = [dict(message) for message in messages]
        if messages and messages[0]['role'] == 'system':
            messages[0]['content'] += '\n\nOutput requirements: ' + CONTRACT
        else:
            messages.insert(0, {'role': 'system', 'content': CONTRACT})
        errors = []
        for attempt in range(3):
            request = [dict(message) for message in messages]
            budget = min(self.max_tokens * (2 ** attempt), 16384)
            if attempt:
                request[0]['content'] += (f'\nCorrection attempt {attempt}: the previous response failed '
                    'the final-answer contract. Start immediately with Answer: and provide the final answer '
                    'within 350 words. Do not include a preliminary reasoning transcript.')
            options = {**kwargs, 'max_new_tokens': budget}
            raw, metadata, hit = self.llm.infer(request, **options)
            if metadata.get('finish_reason') != 'stop':
                errors.append('finish_reason=' + str(metadata.get('finish_reason')))
                continue
            if 'Answer:' not in raw or not raw.split('Answer:', 1)[1].strip():
                errors.append('Missing final Answer: section')
                continue
            return raw, {**metadata, 'qa_repair_attempt': attempt, 'qa_output_budget': budget,
                         'qa_previous_errors': errors}, hit
        raise RuntimeError('QA failed final-answer validation after retries: ' + '; '.join(errors))

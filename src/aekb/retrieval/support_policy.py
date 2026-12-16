"""Final checks on selected evidence, shared by V3.7 retrieval clients."""
import re
from aekb.domain.contracts import EvidenceSupportState as State


def exact_symbol_state(query, items, state):
    """Do not claim support for a code symbol based on a longer identifier."""
    if state not in (State.DIRECT, State.PARTIAL):
        return state
    missing = set(re.findall(r"(?<!\x60)\x60([A-Za-z_]\w*)\x60(?!\x60)", query))
    if missing:
        for item in items:
            for text in (item.content, item.provenance.title, item.provenance.section_path):
                missing.difference_update(re.findall(r"\w+", text or ""))
    return State.INSUFFICIENT if missing else state


def requested_title(query):
    """Recognize explicit, single-title catalog lookups before candidate selection."""
    title = re.fullmatch(
        r'(?:find|locate|show|look up|retrieve)(?: me)?(?: the)?(?: book| reference| work| document)?'
        r'(?: titled| named| called)?\s+["“]([^"”]+)["”](?: in (?:this|the) (?:library|catalog))?[.?!]?',
        query.strip(), re.I,
    )
    return " ".join(title[1].casefold().split()) if title else None


_NON_ENTITY_PROPER = frozenset({
    "section", "chapter", "table", "figure", "theorem", "lemma", "proposition",
    "corollary", "definition", "example", "exercise", "appendix", "part", "unit",
    "step", "phase", "stage", "gate", "monday", "tuesday", "wednesday", "thursday",
    "friday", "saturday", "sunday", "january", "february", "march", "april", "may",
    "june", "july", "august", "september", "october", "november", "december",
    "gb", "mb", "kb", "tb", "ms", "ns", "us", "io", "os", "ui", "api", "sql",
    "http", "https", "json", "xml", "yaml", "csv", "tls", "ssl", "tcp", "udp",
    "cpu", "gpu", "ram", "rom", "url", "uri", "id", "ok", "cli", "mcp", "sdk",
    "rag", "llm", "nli", "ai", "ml", "db", "ci", "cd", "pr", "qa", "sre",
    "code", "data", "system", "server", "service", "cloud", "network", "model",
})


def _extract_specific_entities(query: str) -> list[str]:
    """Extract specific named entities or alphanumeric model tokens from the query."""
    raw_tokens = re.findall(r"[A-Za-z0-9_]+", query or "")
    if not raw_tokens:
        return []
    targets: list[str] = []
    for idx, tok in enumerate(raw_tokens):
        low = tok.casefold()
        if low in _NON_ENTITY_PROPER:
            continue
        has_alpha = any(c.isalpha() for c in tok)
        has_digit = any(c.isdigit() for c in tok)
        if has_alpha and has_digit and len(tok) >= 3:
            targets.append(low)
        elif idx > 0 and tok[0].isupper() and any(c.islower() for c in tok[1:]) and len(tok) >= 3:
            targets.append(low)
    return list(dict.fromkeys(targets))


def _missing_specific_entities(query: str, items) -> list[str]:
    """Identify specific named entities or alphanumeric model tokens absent from all items."""
    targets = _extract_specific_entities(query)
    if not targets:
        return []
    corpus_tokens: set[str] = set()
    for item in items:
        text = f"{item.provenance.title} {item.provenance.section_path} {item.content}".casefold()
        corpus_tokens.update(re.findall(r"[a-z0-9_]+", text))
    return [t for t in targets if t not in corpus_tokens]


def _has_quantity(query, items, terms):
    """A requested year or version alone is not an answer to a quantity question."""
    entities = _extract_specific_entities(query)
    if _missing_specific_entities(query, items):
        return False
    constraints = set(re.findall(r"\b\d+(?:[.,]\d+)*\b", query))
    subjects = {w for w in terms if w.isalpha() and len(w) >= 2} - {"many", "much", "exact", "number", "were", "has", "have"}
    min_req = min(len(subjects), max(2, (len(subjects) + 2) // 3)) if subjects else 0
    for item in items:
        item_words = set(re.findall(r"[a-z0-9_]+", f"{item.provenance.title} {item.provenance.section_path} {item.content}".casefold()))
        if entities and not all(e in item_words for e in entities):
            continue
        for raw_clause in re.split(r"(?<=[.!?])\s+|\n", item.content):
            clause = re.sub(r"^\s*\d+[.)]?\s+", "", raw_clause)
            numbers = set(re.findall(r"\b\d+(?:[.,]\d+)*\b", clause))
            if not constraints <= numbers or not numbers - constraints:
                continue
            words = set(re.findall(r"\w+", clause.casefold()))
            if subjects and len(subjects & words) >= min_req:
                return True
    return False


def refine_support(query, items, state, summary):
    if not items or state == State.CONFLICTING:
        return state, summary
    title = requested_title(query)
    if title:
        if any(" ".join((i.provenance.title or "").casefold().split()) == title and i.provenance.source_id for i in items):
            return State.DIRECT, "An indexed source matches the requested catalog title."
        return State.INSUFFICIENT, "No exact catalog title in the retrieved sources."
    if exact_symbol_state(query, items, state) != state:
        return State.INSUFFICIENT, "Evidence lacks an explicitly requested code identifier."
    if state in (State.DIRECT, State.PARTIAL):
        # Require subject terms to co-occur in one passage, excluding generic request language.
        filler = set("a an the how what when where why which who can could would should is are do does i we to for on of in about and my please give explain describe suggest provide recommend practical advice applies tips guide best way steps tell me help with".split())
        terms = set(re.findall(r"\w+", query.casefold())) - filler
        if re.match(r"^\s*(?:how (?:many|much)|what (?:is the )?exact)\b", query, re.I):
            quantitative = re.search(r"\b(many|much|count|price|cost|discount|bandwidth|size|rate|amount|duration|percentage|latency|capacity|throughput)\b", query, re.I)
            if quantitative and not _has_quantity(query, items, terms):
                return State.INSUFFICIENT, "No local numeric evidence for the requested quantity and constraints."
        if _missing_specific_entities(query, items):
            return State.INSUFFICIENT, "Evidence lacks specific named entity or model identifier from the query."
        if len(terms) >= 2:
            coverage = max(len(terms.intersection(re.findall(r"\w+", f"{i.provenance.title} {i.provenance.section_path} {i.content}".casefold()))) for i in items)
            if coverage == 0:
                return State.OUT_OF_SCOPE, "No subject terms in retrieved evidence."
            if coverage == 1 and len(terms) >= 3:
                return State.INSUFFICIENT, "No passage corroborates multiple subject terms."
            definition = re.fullmatch(r"(?:explain|define|describe)\s+((?:\w+\s+){1,3}\w+)[.?!]?", query.strip(), re.I)
            if definition:
                head = definition[1].casefold().split()[-1]
                if head in terms and not any(
                    head in re.findall(r"\w+", f"{i.provenance.title} {i.provenance.section_path} {i.content}".casefold())
                    for i in items
                ):
                    return State.INSUFFICIENT, "Evidence lacks the requested concept."
    return state, summary

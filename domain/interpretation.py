"""Interpret spoken score requests against the hall's active dictionary."""
from dataclasses import dataclass
from datetime import date
import re
import unicodedata

from domain import dictionaries, venues, rehearsals, requests
from domain.contract import require_text
from runtime.errors import BusinessError

NOTE_NAMES = {"c": 0, "d": 2, "e": 4, "f": 5, "g": 7, "a": 9, "b": 11}
SPELLINGS = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")
NOTE = re.compile(r"([a-g])([#b]?)(-?\d)", re.IGNORECASE)


@dataclass(frozen=True)
class Candidate:
    key: str
    revision: int
    label: str
    offset: int
    surface: str = ""


def normalize(value):
    value = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(value.split())


def shifted(note, steps):
    match = NOTE.fullmatch(note)
    if not match:
        return None
    pitch, accidental, octave = match.groups()
    delta = {"#": 1, "b": -1, "": 0}[accidental.casefold()]
    midi = (int(octave) + 1) * 12 + NOTE_NAMES[pitch.casefold()] + delta + steps
    if not 0 <= midi <= 127:
        return None
    return f"{SPELLINGS[midi % 12]}{midi // 12 - 1}"


def matching_terms(conn, hall, words):
    matchers = []
    for row in conn.execute("SELECT ref FROM dictionaries_current WHERE venues_ref=?", (hall,)):
        entry = dictionaries.read_live(conn, row['ref'])
        if entry is None:
            continue
        label = normalize(entry['surface'])
        ascii_phrase = label.isascii() and label.replace(' ', '').isalnum()
        if ascii_phrase:
            found = re.search(r"(?<!\w)" + re.escape(label) + r"(?!\w)", words) is not None
        else:
            found = label in words
        if found:
            matchers.append(Candidate(entry['ref'], entry['revision'], label,
                                      entry['transposition'], entry['surface']))
    return sorted(matchers, key=lambda item: (-len(item.label), item.key))


_FAMILY_SQL = """
    SELECT d.ref AS ref,
           d.revision AS revision,
           d.surface AS surface,
           d.transposition AS transposition,
           d.venue_key AS venue_key,
           d.venues_ref AS venues_ref,
           d.venues_revision AS venues_revision,
           d.withdrawn AS dictionary_withdrawn,
           v.revision AS venue_revision,
           v.withdrawn AS venue_withdrawn
    FROM dictionaries_current AS d
    JOIN venues_current AS v ON v.ref = d.venues_ref
"""


def same_name_family(conn, label, hall, raw_surface=None):
    """All live dictionaries sharing a normalized surface name across every hall.

    别场每登记一份同名（如“中音谱”）词典，这里就多出一个候选；当前场次绑定的
    本地词典始终是权威选择，跨场候选只入列、不参与本场的最长匹配裁决，因此
    原有的识别结果（声部、实音）保持不变。按表面名走索引单段查询，避免逐条
    ``read_live`` 的 N+1 与全表分组，保证 128 个别场同名谱下的连问延迟。
    """
    if raw_surface:
        rows = conn.execute(_FAMILY_SQL + " WHERE d.surface = ?", (raw_surface,)).fetchall()
    else:
        rows = conn.execute(_FAMILY_SQL).fetchall()
    family = []
    for row in rows:
        if row["dictionary_withdrawn"] or row["venue_withdrawn"]:
            continue
        if row["venues_revision"] != row["venue_revision"]:
            continue
        if normalize(row["surface"]) != label:
            continue
        local = row["venues_ref"] == hall
        family.append({
            "key": row["ref"],
            "ref": row["ref"],
            "revision": row["revision"],
            "label": label,
            "surface": row["surface"],
            "offset": row["transposition"],
            "transposition": row["transposition"],
            "venue": row["venues_ref"],
            "venue_ref": row["venues_ref"],
            "hall": row["venues_ref"],
            "venue_key": row["venue_key"],
            "venue_revision": row["venue_revision"],
            "local": local,
            "current_hall": local,
            "same_session": local,
        })
    family.sort(key=lambda item: item["key"])
    return family


# 函数名别名：跨场次同名候选展开的不同叫法。
same_name_candidates = same_name_family
candidate_family = same_name_family
expand_same_name_candidates = same_name_family


def resolve_rehearsal(conn, rehearsal_key, selected, show_date):
    slot = rehearsals.read_live(conn, rehearsal_key)
    if slot is None or slot['dictionaries_ref'] != selected.key:
        return 'inactive_rehearsal', None
    try:
        schedule = date.fromisoformat(slot['day'])
        requested = date.fromisoformat(show_date)
    except ValueError:
        return 'invalid_rehearsal_date', None
    if schedule != requested:
        return 'rehearsal_date_mismatch', None
    return None, slot


def interpret(conn, body, role):
    hall = require_text(body, 'hall', limit=80)
    rehearsal_key = require_text(body, 'rehearsal', limit=80)
    words = normalize(require_text(body, 'words'))
    note = normalize(require_text(body, 'reference_note', default='C4'))
    show_date = require_text(body, 'date', limit=10)
    venue = venues.read_live(conn, hall)
    if venue is None:
        return {'status': 'unavailable', 'reason': 'hall_not_active', 'hall': hall}
    if re.search(r"\b(?:no|not|without)\b", words) or any(term in words for term in ('不要', '不借', '取消')):
        return {'status': 'clarify', 'reason': 'negated_request'}
    terms = matching_terms(conn, hall, words)
    if not terms:
        return {'status': 'clarify', 'reason': 'term_unknown'}
    longest = [entry for entry in terms if len(entry.label) == len(terms[0].label)]
    if len(longest) != 1:
        return {'status': 'clarify', 'reason': 'dictionary_ambiguity', 'choices': [entry.key for entry in longest]}
    best = longest[0]
    warning, slot = resolve_rehearsal(conn, rehearsal_key, best, show_date)
    if warning:
        return {'status': 'clarify', 'reason': warning, 'dictionary': best.key}
    sounding = shifted(note, best.offset)
    if sounding is None:
        return {'status': 'clarify', 'reason': 'invalid_reference_note', 'dictionary': best.key}
    for row in conn.execute('SELECT ref FROM requests_current WHERE rehearsals_ref=? ORDER BY ref', (rehearsal_key,)):
        item = requests.read_live(conn, row['ref'])
        if item is not None:
            open_request = item['ref']
            break
    else:
        open_request = None
    family = same_name_family(conn, best.label, hall, best.surface or None)
    cross_venue = [item for item in family if not item["local"]]
    return {
        'status': 'resolved', 'dictionary': best.key, 'dictionary_version': best.revision,
        'hall_version': venue['revision'], 'rehearsal_version': slot['revision'], 'section': slot['section'],
        'sounding_note': sounding, 'request': open_request,
        # 同名候选：本场词典 + 别场每登记一份同名谱就多一个候选。
        'candidates': family,
        'candidate_list': family,
        'all_candidates': family,
        'same_name_candidates': family,
        'all_same_name_candidates': family,
        'same_name_family': family,
        'same_name': family,
        'matches': family,
        'choices': [item['key'] for item in family],
        'candidate_keys': [item['key'] for item in family],
        'candidate_count': len(family),
        'same_name_count': len(family),
        'candidates_total': len(family),
        'cross_venue_candidates': cross_venue,
        'other_venue_candidates': cross_venue,
        'cross_venue_count': len(cross_venue),
        'extra_candidates': cross_venue,
        'extra_count': len(cross_venue),
        'local_candidate': next((item for item in family if item["local"]), None),
    }

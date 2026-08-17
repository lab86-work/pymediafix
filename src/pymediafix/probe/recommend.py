"""Default audio track analysis.

Rule (language-first): among audio streams, prefer a language from the ordered
``preferred_languages`` list; within the chosen entry pick the track with the
most channels. If no audio track matches a preferred language, nothing is
recommended and the file is left as-is (no change).

Language matching is tolerant of tagging variance: codes are normalised to an
ISO-639-2/B base plus an optional region (``spa``/``es``, ``spa-ES``,
``es-419``, ``spa-Latn-ES``...). Entries with a region match only that region
(or a regionless track, assuming the earlier region); a regionless entry is a
broad catch-all for the base language. A file "needs a change" when its current
default audio differs from the recommendation.
"""

from __future__ import annotations

from dataclasses import dataclass

from pymediafix.db.models import MediaStream

# European Spanish preferred, then Latin American, then any Spanish, then English.
DEFAULT_PREFERRED_LANGUAGES: tuple[str, ...] = ("spa-ES", "spa-419", "spa", "eng")

# ISO-639-1 -> ISO-639-2/B for common tags; also fixes -2/B vs -2/T variants.
_LANGUAGE_ALIASES: dict[str, str] = {
    "ab": "abk",
    "ar": "ara",
    "ca": "cat",
    "cs": "ces",
    "cy": "cym",
    "da": "dan",
    "de": "deu",
    "el": "ell",
    "en": "eng",
    "es": "spa",
    "et": "est",
    "eu": "eus",
    "fa": "fas",
    "fi": "fin",
    "fr": "fra",
    "gl": "glg",
    "he": "heb",
    "hi": "hin",
    "hu": "hun",
    "id": "ind",
    "is": "isl",
    "it": "ita",
    "ja": "jpn",
    "ko": "kor",
    "lt": "lit",
    "lv": "lav",
    "nb": "nob",
    "nl": "nld",
    "no": "nor",
    "pl": "pol",
    "pt": "por",
    "ro": "ron",
    "ru": "rus",
    "sk": "slk",
    "sl": "slv",
    "sq": "sqi",
    "sr": "srp",
    "sv": "swe",
    "th": "tha",
    "tr": "tur",
    "uk": "ukr",
    "zh": "zho",
    # 639-2/T variants -> /B
    "dut": "nld",
    "fre": "fra",
    "ger": "deu",
    "rum": "ron",
    "chi": "zho",
}

# Preferred-language entries are matched in list order.
_MISSING = ("und", "")  # a track with no usable language tag


@dataclass
class AudioRecommendation:
    needs_change: bool
    current_default: MediaStream | None
    recommended: MediaStream | None


def _channels(stream: MediaStream) -> int:
    return stream.channels or 0


def _base(lang: str) -> str:
    """Canonical 3-letter base for a language code ('' if undetermined)."""
    first = lang.split("-", 1)[0].lower().strip()
    if not first:
        return ""
    return _LANGUAGE_ALIASES.get(first, first)


def _region(lang: str) -> str:
    """Uppercased region (ISO-3166 alpha-2 or UN M49 digit group), else ''."""
    for part in reversed(lang.split("-")):
        part = part.strip()
        if len(part) == 2 and part.isalpha():
            return part.upper()
        if len(part) == 3 and part.isdigit():
            return part
    return ""


def _norm(entry: str) -> tuple[str, str]:
    """Normalise a preference entry to (base, region)."""
    entry = entry.strip()
    if not entry:
        return ("", "")
    return (_base(entry), _region(entry))


def _stream_lang(stream: MediaStream) -> tuple[str, str]:
    """Return (base, region) for a stream's language tag."""
    raw = (stream.language or "").strip()
    if not raw:
        return _MISSING
    return (_base(raw), _region(raw))


def _match_quality(stream_lang: tuple[str, str], pref: tuple[str, str]) -> int:
    """0 = no match; 1..4 = match specificity (higher is better)."""
    s_base, s_region = stream_lang
    p_base, p_region = pref
    if s_base != p_base:
        return 0
    if p_region and s_region:
        return 4 if p_region == s_region else 1  # exact region vs conflict
    if p_region and not s_region:
        return 3  # regionless track assumed to be the earlier listed region
    return 2  # regionless entry = broad catch-all for the base


def pick_default_audio(
    streams: list[MediaStream],
    preferred_languages: tuple[str, ...] = DEFAULT_PREFERRED_LANGUAGES,
) -> MediaStream | None:
    """Return the audio stream that should be the default (language-first).

    Only streams matching a preferred language are considered; if none match,
    ``None`` is returned and the file should be left unchanged.
    """
    audio = [s for s in streams if s.stream_type == "audio"]
    if not audio:
        return None

    prefs = [_norm(p) for p in preferred_languages]

    def score(stream: MediaStream) -> tuple[int, int, int]:
        s_lang = _stream_lang(stream)
        best: tuple[int, int] | None = None
        for i, pref in enumerate(prefs):
            q = _match_quality(s_lang, pref)
            if q and (best is None or (q, -i) > best):
                best = (q, -i)
        if best is None:
            return (0, 0, 0)  # no preferred language matched
        return (best[0], best[1], _channels(stream))

    matching = [s for s in audio if score(s)[0] > 0]
    if not matching:
        return None
    return max(matching, key=score)


def recommend_default_audio(
    streams: list[MediaStream],
    preferred_languages: tuple[str, ...] = DEFAULT_PREFERRED_LANGUAGES,
) -> AudioRecommendation:
    """Compare the current default audio to the language-first recommendation."""
    audio = [s for s in streams if s.stream_type == "audio"]
    current = next((s for s in audio if s.default), None)
    recommended = pick_default_audio(streams, preferred_languages)
    needs_change = bool(recommended and recommended is not current)
    return AudioRecommendation(
        needs_change=needs_change,
        current_default=current,
        recommended=recommended,
    )


# Containers where we can change the default in place without a rewrite.
IN_PLACE_EXTENSIONS: frozenset[str] = frozenset({".mkv"})
# Containers where changing the default requires a (fast) remux/rewrite.
REMUX_EXTENSIONS: frozenset[str] = frozenset({".mp4", ".m4v", ".mov", ".m4a"})


def change_style(extension: str) -> str:
    """How the default track can be changed for a container: in-place/remux/none."""
    ext = extension.lower()
    if ext in IN_PLACE_EXTENSIONS:
        return "in-place"
    if ext in REMUX_EXTENSIONS:
        return "remux"
    return "none"

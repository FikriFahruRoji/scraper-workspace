"""Rule-based suspicion score for bot-like or spammy rows. An indication, never proof."""
import re
from functools import cache
from pathlib import Path

import pandas as pd

from . import analysis as an
from . import social
from .preprocess import URL_RE

WEIGHTS = {"berulang": 0.5, "spam": 0.4, "beruntun": 0.3, "tanpa_huruf": 0.2}
REASONS = {"berulang": "teks berulang lintas akun", "spam": "pola spam/promo",
           "beruntun": "posting beruntun", "tanpa_huruf": "tanpa huruf"}
NOTE = "Skor ini indikasi, bukan bukti bot."

SPAM_FILE = Path(__file__).parent / "resources" / "spam_kata.txt"
# Indonesian mobile numbers: 08… or +62 8…, digit groups of 3+ split by one space or hyphen, so dates such as
# 08-10-2024 (with or without a quantity after them) and opening hours do not count.
PHONE_RE = re.compile(r"(?<!\d)(?:\+?62[\s-]?|0)8\d{2,}(?:[\s-]\d{3,})*(?!\d)")
PHONE_DIGITS = range(10, 14)
MIN_REPEAT_WORDS = 6
LETTER_RE = re.compile(r"[^\W\d_]")
ANONYMOUS = {"pembeli", "anonim", "anonymous", "pengguna", "pengguna shopee", "pengguna tokopedia"}
SIMILARITY = 0.9
BURST_POSTS = 5
BURST_WINDOW = pd.Timedelta(minutes=10)
TEXT = "_teks"


@cache
def spam_pattern():
    lines = (line.strip() for line in SPAM_FILE.read_text(encoding="utf-8").splitlines())
    phrases = [line for line in lines if line and not line.startswith("#")]
    if not phrases:
        return None
    return re.compile(r"(?<!\w)(?:" + "|".join(re.escape(p) for p in phrases) + r")(?!\w)", re.IGNORECASE)


def is_anonymous(account):
    account = str(account).strip()
    return not account or "*" in account or account.lower() in ANONYMOUS


def _phone(text):
    return any(sum(char.isdigit() for char in match.group()) in PHONE_DIGITS for match in PHONE_RE.finditer(text))


def _spam(text):
    pattern = spam_pattern()
    return bool(URL_RE.search(text) or _phone(text) or (pattern and pattern.search(text)))


def _repeated(frame, author):
    """Row positions in a near-duplicate group spread over several accounts (or 3+ copies without accounts)."""
    long_enough = frame[TEXT].str.split().str.len() >= MIN_REPEAT_WORDS
    candidates = frame.assign(**{TEXT: frame[TEXT].where(long_enough, "")})
    table, membership, _ = social.near_duplicates(candidates, TEXT, SIMILARITY, author)
    if table.empty:
        return set()
    if author is None:
        groups = set(table.loc[table["Teks"] >= 3, "Grup"])
    else:
        groups = set(table.loc[table["Akun berbeda"] >= 2, "Grup"])
        anonymous = frame.loc[membership.index, author].eq("")
        counts = anonymous.groupby(membership.to_numpy()).sum()
        groups |= set(counts.index[counts >= 3])
    return set(membership.index[membership.isin(groups)])


def _bursts(frame, author, date):
    """Row positions inside any run of 5 consecutive posts by one named account within 10 minutes."""
    data = pd.DataFrame({"akun": frame[author].fillna("").astype(str).str.strip(),
                         "waktu": an.parse_dates(frame[date])})
    data = data[~data["akun"].map(is_anonymous) & data["waktu"].notna()]
    flagged = set()
    for _, group in data.groupby("akun"):
        group = group.sort_values("waktu")
        times, index = group["waktu"].tolist(), group.index.tolist()
        for start in range(len(times) - BURST_POSTS + 1):
            if times[start + BURST_POSTS - 1] - times[start] <= BURST_WINDOW:
                flagged.update(index[start:start + BURST_POSTS])
    return flagged


def score_rows(rows, texts):
    """(scores, reasons, skipped) per row: summed signal weights, their reasons, and signals that could not run."""
    if not rows:
        return [], [], []
    frame = pd.DataFrame(rows).reset_index(drop=True)
    frame[TEXT] = ["" if pd.isna(text) else str(text) for text in texts]
    skipped = []
    author = social.author_column(frame)
    names = None
    if author is not None:
        names = frame[author].fillna("").astype(str).str.strip()
        frame[author] = names.where(~names.map(is_anonymous), "")
    hits = {key: set() for key in WEIGHTS}

    if len(frame) > an.MAX_DOCUMENTS:
        skipped.append(f"teks berulang lintas akun: hanya {an.MAX_DOCUMENTS} teks pertama dibandingkan")
    named = author is not None and frame[author].ne("").any()
    hits["berulang"] = _repeated(frame, author if named else None)
    hits["spam"] = set(frame.index[frame[TEXT].map(_spam)])
    hits["tanpa_huruf"] = set(frame.index[frame[TEXT].str.strip().ne("")
                                          & ~frame[TEXT].str.contains(LETTER_RE)])
    dates = an.date_columns(frame.drop(columns=[TEXT])) if author is not None else []
    if author is None or not dates:
        skipped.append("posting beruntun: tidak ada kolom akun atau tanggal")
    else:
        hits["beruntun"] = _bursts(frame, author, dates[0])

    scores, reasons = [], []
    for position in range(len(frame)):
        found = [key for key in WEIGHTS if position in hits[key]]
        scores.append(round(sum((WEIGHTS[key] for key in found), 0.0), 2))
        reasons.append("; ".join(REASONS[key] for key in found))
    return scores, reasons, skipped

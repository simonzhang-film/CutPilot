"""Local, reviewable edit suggestions for Chinese interview transcripts."""
from bisect import bisect_right
from difflib import SequenceMatcher
import math
import re
import unicodedata

SUGGESTIONS_COLUMN = "精剪建议"
FILLER = re.compile(
    r"(?:^|[，、。！？；,.!?;\s])(?:那个|这个|就是|然后呢|怎么说呢|你知道吧|我跟你说|"
    r"就是说|怎么讲呢|对吧|额)(?=$|[，、。！？；,.!?;\s])|[嗯呃唔]+"
)
RESTART = re.compile(r"^(?:不是[,，]|不对[,，]|我重说|重来一遍|我的意思是|应该说)")
POINT = re.compile(r"我最大的感受|真正重要的|最重要的是|后来我才明白|我终于明白|"
                   r"最让我|印象最深|关键是|我想说的是|从那以后|最难忘")
REPEATED_START = re.compile(r"^([\u4e00-\u9fff]{2,10})(?:[，、,.…\s]+)\1")
WORD = re.compile(r"[^\w\u4e00-\u9fff]", re.UNICODE)


def _normalize(text):
    return WORD.sub("", unicodedata.normalize("NFKC", text).lower())


def interview_suggestions(rows, silences=()):
    """Return one list of labels per row without editing the transcript."""
    labels = [[] for _ in rows]
    normalized = [_normalize(str(row.get("台词内容") or "")) for row in rows]
    by_start = sorted(
        (float(row["开始(s)"]), i) for i, row in enumerate(rows)
        if row.get("保留", True) and math.isfinite(float(row["开始(s)"]))
    )
    starts = [start for start, _ in by_start]
    for start, end in silences:
        if not starts or end - start + 1e-6 < 1.2:
            continue
        slot = bisect_right(starts, start) - 1
        next_slot = bisect_right(starts, end + .1) - 1
        if slot < 0:
            # Opening silence belongs to the first line only when it leads into it.
            if starts[0] - end > .7:
                continue
            index = by_start[0][1]
        else:
            previous = by_start[slot][1]
            next_pos = min(slot + 1, len(starts) - 1)
            if float(rows[previous]["结束(s)"]) > start + .18:
                index = previous
            elif next_pos > slot and (next_slot > slot or abs(starts[next_pos] - end) <= .7):
                index = by_start[next_pos][1]
            else:
                continue
        labels[index].append(f"长停顿 {end-start:.1f} 秒（{start:.1f}–{end:.1f} 秒）")

    previous_answers = []
    for index, row in enumerate(rows):
        if not row.get("保留", True):
            continue
        text = str(row.get("台词内容") or "").strip()
        compact = normalized[index]
        fillers = FILLER.findall(text)
        if fillers:
            terms = [term.strip("，、。！？；,.!?; ") for term in fillers]
            labels[index].append("口头禅 · " + "、".join(dict.fromkeys(terms[:4])))
        previous = previous_answers[-1] if previous_answers else None
        if RESTART.search(text) or REPEATED_START.search(text) or (
            previous is not None and len(compact) >= 6 and compact == normalized[previous]
        ):
            labels[index].append("重说")
        elif len(compact) >= 12:
            for earlier in reversed(previous_answers[-20:]):
                other = normalized[earlier]
                if len(other) < 12 or min(len(compact), len(other)) / max(len(compact), len(other)) < .78:
                    continue
                if SequenceMatcher(None, compact[:500], other[:500], autojunk=False).ratio() >= .84:
                    labels[index].append(f"近似重复回答 · 与第 {earlier+1} 句相似")
                    break
        if 14 <= len(compact) <= 100 and POINT.search(text) and "重说" not in labels[index] \
                and not any(label.startswith("近似重复回答") for label in labels[index]):
            if row.get("标签") != "#金句":
                labels[index].append("金句候选")
        if compact:
            previous_answers.append(index)
    return labels


def saved_interview_pauses(suggestions):
    """Recover the recorded pause ranges when a saved transcript is split again."""
    pauses = set()
    for text in suggestions:
        for start, end in re.findall(r"长停顿 [0-9.]+ 秒（([0-9.]+)–([0-9.]+) 秒）", str(text)):
            pauses.add((float(start), float(end)))
    return sorted(pauses)

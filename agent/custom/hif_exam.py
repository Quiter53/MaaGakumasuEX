"""HIF qualification thresholds and stat allocation. No OCR or game state.

All vectors use Vo, Da, Vi order. The line table uses the idol's ranked
attributes, never the descending order of the three current stats.
See docs/zh_cn/HIF选拔路线.md for the video, estimates and assumptions.
"""

from functools import lru_cache
from itertools import product
from dataclasses import dataclass

COLORS = ("Vo", "Da", "Vi")
EXAMS = (7, 13, 20)
STARS = (150, 300, 550)
SCORE_GOALS = (14000, 150000, 390000)
FULL_STARS = (14001, 146364, 390910)
# At these observed totals the stat award has already reached its cap.
# The exact first score that pays full stats is not known.
FULL_STATS_OBSERVED = (10463, 80611, 204894)
# Q1–Q3 plus the R1/R2 line, used only as a late tie-break.
LINES = {
    "balanced": ((297, 222, 173), (586, 436, 341), (989, 736, 575), (1871, 1392, 1088)),
    "peak": ((312, 208, 174), (614, 410, 342), (1036, 691, 576), (1961, 1308, 1090)),
}
BALANCED = frozenset(("花海咲季", "葛城リーリヤ", "葛城莉莉娅", "篠澤広", "筱泽广", "十王星南", "花海佑芽", "姫崎莉波", "姬崎莉波"))
PEAK = frozenset(
    ("月村手毬", "藤田ことね", "藤田琴音", "雨夜燕", "有村麻央", "倉本千奈", "仓本千奈", "紫雲清夏", "紫云清夏", "秦谷美鈴", "秦谷美铃")
)
# Each entry contains the normal and SP pair of (main, secondary) gains.
COURSES = {
    2: ((50, 10), (60, 20)),
    4: ((60, 20), (80, 50)),
    9: ((70, 10), (80, 20)),
    11: ((80, 30), (100, 60)),
    15: ((90, 10), (100, 20)),
    18: ((100, 40), (120, 70)),
}
CLASSES = {3: 120, 6: 120, 10: 150, 17: 150}
DAYS = tuple(sorted(CLASSES.keys() | COURSES.keys()))


def idol_type(name):
    return "balanced" if name in BALANCED else "peak" if name in PEAK else "either"


def stage(day):
    if type(day) is not int or not 1 <= day <= 20:
        raise ValueError("不在 HIF 选拔日程内")
    return next(i for i, exam in enumerate(EXAMS) if day <= exam)


@dataclass(frozen=True)
class Board:
    # Order and type are independent. E.g. 月村手毬 and 篠澤広 both use
    # Vo,Da,Vi but have different lines.
    order: tuple = COLORS
    kind: str = "balanced"
    training: str = "auto"
    sp_first: bool = False

    def __post_init__(self):
        if len(self.order) != 3 or set(self.order) != set(COLORS):
            raise ValueError("审查属性顺序无效")
        if self.kind not in (*LINES, "either") or self.training not in (*COLORS, "auto") or type(self.sp_first) is not bool:
            raise ValueError("审查或训练设置无效")

    def line(self, index):
        thresholds = LINES[self.kind][index] if self.kind in LINES else tuple(map(max, zip(*(table[index] for table in LINES.values()))))
        return tuple(thresholds[self.order.index(color)] for color in COLORS)

    def training_color(self, rates):
        if self.training in COLORS:
            return self.training
        # A small bonus advantage need not outweigh more turns in the
        # principal color. An unambiguous specialization can override it.
        return max(self.order, key=lambda c: rates[COLORS.index(c)] - (0, 35, 60)[self.order.index(c)])

    def scoring_color(self, stats, rates, index):
        train = self.training_color(rates)
        line = self.line(index)
        if any(v < t for v, t in zip(stats, line)):
            return self.order[0]
        # A suggestion only. Never instruct the battle policy to waste a turn.
        other = [c for c in self.order if c != train]
        return max(
            other, key=lambda c: max(0, self.line(index + 1)[COLORS.index(c)] - stats[COLORS.index(c)]) / self.line(index + 1)[COLORS.index(c)]
        )


@dataclass(frozen=True)
class Choice:
    color: str
    sp: bool = False
    sub: str | None = None

    def __post_init__(self):
        if self.color not in COLORS or self.sub not in (*COLORS, None) or self.sub == self.color or type(self.sp) is not bool:
            raise ValueError("课程颜色无效")


@dataclass(frozen=True)
class Decision:
    choice: Choice
    line: tuple
    missing: tuple
    forecast: tuple
    reason: str


def gaps(stats, line):
    return tuple(max(0, threshold - now) for now, threshold in zip(stats, line))


def first_at_risk(board, stats):
    """After day 4, only one 120-point class remains before Q1."""
    missing = gaps(stats, board.line(0))
    return sum(value > 0 for value in missing) > 1 or max(missing) > CLASSES[6]


def add(stats, gains, cap):
    return tuple(min(cap, value + delta) for value, delta in zip(stats, gains))


def boosted(value, rate):
    # Tenths of a percentage point. Conservatively discard rounding gains.
    return value + value * rate // 1000


def lesson_stars(day, sp):
    if day not in COURSES:
        raise ValueError("没有公开课程")
    return (30 if sp else 20) if day in (2, 9, 15) else (10 if sp else 5)


def exam_stars(index, score):
    """Base stars by score, with the game's round-up at each segment."""
    if index not in range(3) or type(score) is not int or score < 0:
        raise ValueError("选拔考试分数无效")
    if score >= FULL_STARS[index]:
        return (40, 110, 110)[index]
    if index == 0:
        if score <= 3000:
            return (score + 149) // 150
        if score <= 7000:
            return 20 + ((score - 3000) * 3 + 999) // 1000
        return 32 + (score - 7000 + 999) // 1000
    low, mid = (30000, 70000) if index == 1 else (100000, 200000)
    if score <= low:
        return (score * 55 + low - 1) // low
    if score <= mid:
        return 55 + ((score - low) * 33 + mid - low - 1) // (mid - low)
    divisor = 80000 if index == 1 else 200000
    return 88 + ((score - mid) * 22 + divisor - 1) // divisor


def exam_gains(index, scores, rates, total_gain=None):
    """Allocate the combined pre-bonus reward, with fractional carry.

    An observed combined gain is required when a low score makes the
    reward unknown. The formula below the cap is a community estimate.
    """
    if index not in range(3) or len(scores) != 3 or any(type(s) is not int or s < 0 for s in scores):
        raise ValueError("三色得分无效")
    total = sum(scores)
    base, pool = ((20, 80), (80, 200), (100, 220))[index]
    maximum = base * 3 + pool
    if total_gain is None and total >= FULL_STATS_OBSERVED[index]:
        total_gain = maximum
    if type(total_gain) is not int or not 0 <= total_gain <= maximum or not total:
        raise ValueError("未确认本场的属性奖励合计")
    result = [0] * 3
    carry = 0
    for i in sorted(range(3), key=scores.__getitem__):
        raw, carry = divmod(total_gain * (base * total + pool * scores[i]) + carry, maximum * total)
        result[i] = boosted(raw, rates[i])
    return tuple(result)


def gains(day, choice, rates):
    if day in CLASSES:
        return tuple(CLASSES[day] if color == choice.color else 0 for color in COLORS)
    main, sub = COURSES[day][int(choice.sp)]
    return tuple(boosted(main if color == choice.color else sub if color == choice.sub else 0, rate) for color, rate in zip(COLORS, rates))


@lru_cache(maxsize=512)
def _suffixes(day, rates):
    # No guessed SP, secondary stat, support proc or future exam reward.
    # Enumerate every remaining distribution up to the *next* exam only.
    later = [d for d in DAYS if day < d < EXAMS[stage(day)]]
    results = {(0, 0, 0)}
    for future in later:
        deltas = [gains(future, Choice(c), rates) for c in COLORS]
        results = {tuple(a + b for a, b in zip(s, delta)) for s, delta in product(results, deltas)}
    return tuple(sorted(results))


def _coverage(stats, line):
    deficits = gaps(stats, line)
    worst = max(d * 10000 // t for d, t in zip(deficits, line))
    return (sum(d == 0 for d in deficits), -worst, -sum(deficits))


@lru_cache(maxsize=512)
def _remaining_offers(day, rates):
    # Every decision leaves at most one more public lesson before the exam.
    later = next((d for d in COURSES if day < d < EXAMS[stage(day)]), None)
    if later is None:
        return ()
    return tuple(tuple(gains(later, Choice(main, sp, sub), rates) for sp in (False, True) for sub in COLORS if sub != main) for main in COLORS)


def _ways_to_recover(day, stats, line, rates):
    """Count viable boards only to break a tie between incomplete plans.

    Each of three colors has four possible (normal/SP, secondary) combinations.
    A class before that lesson must be chosen *before* seeing its offers.
    After day 4, the final class can respond to the actual outcome. No assumed
    future SP or secondary gain enters the reported conservative forecast.
    """
    pairs = _remaining_offers(day, rates)
    if not pairs:
        return 0
    before = {2: CLASSES[3], 9: CLASSES[10], 15: CLASSES[17]}.get(day, 0)
    after = CLASSES[6] if day in (2, 3) else 0
    need = gaps(stats, line)
    best = 0
    for k in range(3 if before else 1):
        a, b, c = (max(0, g - (before if j == k else 0)) for j, g in enumerate(need))
        missed = 1
        for variants in pairs:
            viable = 0
            for x, y, z in variants:
                if (x >= a and y >= b and z >= c) or (
                    after
                    and (
                        (x + after >= a and y >= b and z >= c)
                        or (x >= a and y + after >= b and z >= c)
                        or (x >= a and y >= b and z + after >= c)
                    )
                ):
                    viable += 1
            missed *= len(variants) - viable
        best = max(best, 64 - missed)
    return best


@lru_cache(maxsize=8192)
def decide(board, day, stats, rates, cap, choices, hp=None, reserve=0):
    """Re-plan on each verified schedule. Future courses are a lower bound."""
    if day not in DAYS or not choices or len({c.color for c in choices}) != len(choices):
        raise ValueError("没有可比较的独立课程")
    if (
        len(stats) != 3
        or len(rates) != 3
        or not all(type(x) is int and 0 <= x <= cap for x in stats)
        or not all(type(x) is int and 0 <= x <= 2000 for x in rates)
    ):
        raise ValueError("属性或加成无效")
    exam = stage(day)
    line, next_line = board.line(exam), board.line(exam + 1)
    training = board.training_color(rates)
    lesson = day in COURSES
    future = _suffixes(day, rates)
    affordable = [c for c in choices if not lesson or hp is None or hp >= (8 if c.sp else 6)]
    preferred = [c for c in affordable if not lesson or hp is None or hp >= reserve + (8 if c.sp else 6)]
    valid = preferred or affordable
    if not valid:
        return None
    if board.sp_first and lesson and any(c.sp for c in valid):
        valid = [c for c in valid if c.sp]

    def evaluate(choice):
        now = add(stats, gains(day, choice, rates), cap)
        projected = max((add(now, extra, cap) for extra in future), key=lambda v: (_coverage(v, line), _coverage(v, next_line)))
        guaranteed, worst, total = _coverage(projected, line)
        potential = _ways_to_recover(day, now, line, rates) if guaranteed < 3 and max(line) <= cap else 0
        cover = (guaranteed, potential, worst, total)
        direct = _coverage(now, line)
        order = -board.order.index(choice.color)
        available = sum(now) - sum(stats)
        if lesson:
            # Among plans that still cover Q, preserve SP, then specialize.
            main = COLORS.index(choice.color)
            usable = now[main] - stats[main] >= COURSES[day][int(choice.sp)][0] // 2
            focus = choice.color == training
            # A point that closes the current gap is worth an extra half
            # point here. Manual specialization breaks safe SP ties first.
            rank = (cover, usable, choice.sp, board.training != "auto" and focus, direct[0], 2 * available + direct[2], focus, order)
        else:
            # Classes don't multiply with the stat bonus. Repair holes before
            # pursuing the following exam and the high-coverage first color.
            next_need = gaps(stats, next_line)[COLORS.index(choice.color)]
            # A tie in guaranteed circles allows a small preference for the
            # color with more turns. Thirty is a quarter of an early class.
            rank = (cover, min(available, next_need) > 0, direct[2] + order * 30, min(available, next_need), direct)
        return rank, choice, projected

    _, winner, forecast = max(map(evaluate, valid), key=lambda row: row[0])
    if lesson and not winner.sp and any(c.sp for c in choices):
        reason = "给后续课程留体力" if not any(c.sp for c in valid) else "普通课更能补审查缺口或避免属性溢出"
    elif not lesson:
        reason = "授业补单圈缺口" if any(gaps(stats, line)) else "给下一场薄弱属性留余量"
    elif any(gaps(forecast, line)):
        reason = "尚不能保证三色单圈，尽量缩小缺口"
    else:
        reason = "保留达线方案，比较 SP、主副属性收益和主练色"
    return Decision(winner, line, gaps(stats, line), forecast, reason)

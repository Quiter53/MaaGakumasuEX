"""Decisions shared by HIF qualifiers and Lab. No controller, OCR or saved state."""

import json
from pathlib import Path
from functools import cached_property
from dataclasses import dataclass

ROUTES = {"score": "打分压缩", "ss": "四金／五金 SS", "main": "SSS 主卡盲刷", "side": "SS／SSS 副卡精刷"}
MAKING = frozenset(("ss", "main", "side"))
PLANS = {"好调": 2, "集中": 2, "干劲": 3, "好印象": 3, "强气": 4, "全力": 4}
NATIONAL = "国民的アイドル"
DEFAULT_DAYS = (
    "supply",
    "lesson",
    "class",
    "lesson",
    "outing",
    "class",
    "exam",
    "supply",
    "lesson",
    "class",
    "lesson",
    "guidance",
    "exam",
    "supply",
    "lesson",
    "supply",
    "class",
    "lesson",
    "shop",
    "exam",
)
# Actions that must fit between two opportunities to recover HP.
OUTING_BUDGET = {8: 21, 14: 21, 16: 13}


_PUNCTUATION = str.maketrans({"＋": "+", "！": "!", "？": "?", "〜": "~", "～": "~"})


def key(name):
    """Same punctuation and upgrade normalization as card_visual, without numpy."""
    return "".join(str(name or "").strip().translate(_PUNCTUATION).rstrip("+").split())


@dataclass(frozen=True)
class Facts:
    name: str
    rarity: str
    plan: int
    origin: str
    conversion: bool
    level: int
    extra: bool
    once: bool
    unique: bool
    customizations: int

    @property
    def low_r(self):
        # Conversion-only cards have a zero unlock level too.
        return self.origin == "none" and self.rarity == "R" and not self.conversion and self.level <= 2


def _catalog():
    data = json.loads(Path(__file__).with_name("hif_cards.json").read_text(encoding="utf8"))
    if data["fields"] != list(Facts.__annotations__)[1:]:
        raise ValueError("HIF 卡片属性列与程序版本不符")
    return {key(name): Facts(name, *row) for name, row in data["cards"].items()}


CARDS = _catalog()


def names(values):
    return frozenset(key(value) for value in values if key(value))


# These are small engines, not a requirement to collect the whole list.
ENGINES = {
    "好调": ("シュプレヒコール", "魅惑の視線", "至高のエンタメ", "バズワード"),
    "集中": ("存在感", "シュプレヒコール", "精神統一", "魅惑の視線", "天賦の才", "脚光"),
    "好印象": ("オトメゴコロ", "ゆめみごこち", "みんな大好き", "きらきら紙吹雪"),
    "干劲": ("ゆめみごこち", "きらきら紙吹雪", "届いて！", "せのびの魔法"),
    "强气": ("総合芸術", "輝け！", "心・技・体", "タフネス"),
    "全力": ("トレンドリーダー", "積み重ね", "あふれ出る想い", "輝け！"),
}
SUPPORT = {
    "好调": ("シュプレヒコール", "天真爛漫", "祝福", "鳴り止まない拍手", "ハイタッチ"),
    "集中": ("静かな意志", "願いの力", "ひと呼吸", "スリリング", "鳴り止まない拍手"),
    "好印象": ("幸せのおまじない", "止められない想い", "びしっとキメ顔", "夢色リップ", "輝くキミへ"),
    "干劲": ("私がスター", "イメトレ", "ワクワクが止まらない", "やる気は満点", "本番前夜"),
    "强气": ("オープニングアクト", "達成感", "本領発揮", "プライド", "モチベ"),
    "全力": ("全身全霊", "クライマックス", "アイドルになります", "覚悟", "忍耐力"),
}
# One bridge for qualifying. Keep it until a main-round handoff, not merely
# until the second qualifier. Explicit targets always outrank bridges.
BRIDGES = {"好调": "バズワード", "集中": "脚光", "好印象": "成長痛", "干劲": "成長痛", "强气": "総合芸術", "全力": "積み重ね"}
SHARED = names(("アイドル宣言", "アイドル魂", "仕切り直し"))


# Representative effect-related offers. Not a drop table. An observed
# scenario has precedence over these deliberately narrower synthetic pools.
RELATED = {
    "好调": "深呼吸 ペース配分 エキサイト 演出計画 トークタイム 破竹の勢い 立ち位置チェック 魅惑のパフォーマンス 至高のエンタメ 国民的アイドル 魅惑の視線 シュプレヒコール",
    "集中": "楽観的 ペース配分 飛躍 天真爛漫 ハイタッチ コール＆レスポンス 至高のエンタメ 国民的アイドル 存在感 静かな意志 精神統一 脚光",
    "好印象": "パステル気分 励まし 夢色リップ 手拍子 輝くキミへ 私がスター みんな大好き オトメゴコロ びしっとキメ顔 成長痛 幸せのおまじない",
    "干劲": "思い出し笑い 夢色リップ デイドリーミング 届いて！ リズミカル 手書きのメッセージ 私がスター やる気は満点 イメトレ ワクワクが止まらない",
    "强气": "スターライト 精一杯 形勢逆転 せーのっ！ 第一印象 始まりの笑顔 オーバードライブ アンダンテ 総合芸術 全身全霊 エンターテイナー フルスロットル 一心不乱",
    "全力": "ジャストアピール ラッキー♪ 積み重ね ノンストップ セッティング アッチェレランド 潜在能力 モチベ 切磋琢磨 リスキーチャンス 翔び立て！ 輝け！ 覚悟 本領発揮 羽ばたけ！ 汗と成長 トレンドリーダー",
}


@dataclass(frozen=True)
class Target:
    name: str
    upgrade: str = "any"

    def __post_init__(self):
        object.__setattr__(self, "name", key(self.name))
        if self.name not in CARDS or self.upgrade not in ("any", "base", "upgraded"):
            raise ValueError(f"无效的 HIF 目标牌或强化条件 {self.name}")

    def matches(self, upgraded):
        return self.upgrade == "any" or upgraded is (self.upgrade == "upgraded")


@dataclass(frozen=True)
class Card:
    name: str
    upgraded: bool | None = None
    # An explicitly observed removal of the once-per-lesson limit changes
    # the loop. A '+' or customization count alone cannot identify that option.
    repeatable: bool | None = None

    def __post_init__(self):
        object.__setattr__(self, "name", key(self.name))

    @property
    def facts(self):
        return CARDS.get(self.name)

    @property
    def once(self):
        if self.repeatable is not None:
            return not self.repeatable
        return self.facts.once if self.facts else None


@dataclass(frozen=True)
class Rating:
    value: int
    reason: str
    keep: bool = False
    buy: bool = False


@dataclass(frozen=True)
class Decision:
    action: str
    index: int | None
    reason: str


@dataclass(frozen=True)
class Needs:
    patch: int | None = None
    stars: int | None = None
    pending: int = 0
    related: int = 0
    general: int = 0
    at_risk: bool = False
    points: int | None = None

    def __post_init__(self):
        if type(self.pending) is not int or not 0 <= self.pending <= 6:
            raise ValueError("预计仍会给牌的支援数应为 0 至 6")
        if self.patch is not None and not 0 <= self.patch <= 20:
            raise ValueError("HIF 徽章剩余次数应为 0 至 20")
        if self.points is not None and (type(self.points) is not int or self.points < 0):
            raise ValueError("P 点无效")

    @property
    def to_use(self):
        # Reserve one acquisition in the main round. An unread badge is
        # not an exhausted badge, even after the last qualifier outing.
        return None if self.patch is None else max(0, self.patch - 1 - self.pending)


@dataclass(frozen=True)
class Plan:
    route: str
    career: str
    targets: tuple[Target, ...] = ()
    black: frozenset[str] = frozenset()
    white: frozenset[str] = frozenset()
    combo: str | None = None
    limited: frozenset[str] = frozenset()
    bridge: str | None = None
    star_first: bool = False

    def __post_init__(self):
        if self.route not in ROUTES:
            raise ValueError(f"未知的 HIF 选拔路线 {self.route}")
        if type(self.star_first) is not bool:
            raise ValueError("优先补星开关无效")
        for field in ("black", "white", "limited"):
            object.__setattr__(self, field, names(getattr(self, field)))
        pair = key("脚光" if self.combo is None and self.career == "集中" else self.combo)
        # A saved sense preset may still be active when training another idol.
        if (
            PLANS.get(self.career) != 2
            or pair not in CARDS
            or CARDS[pair].plan not in (1, 2)
            or pair == NATIONAL
            or self.black.intersection((pair, NATIONAL))
        ):
            pair = ""
        object.__setattr__(self, "combo", pair)
        bridge = BRIDGES.get(self.career, "") if self.bridge is None else self.bridge
        object.__setattr__(self, "bridge", key(bridge) if self.route in ("ss", "side") else "")

    @property
    def making(self):
        return self.route in MAKING

    @cached_property
    def requested(self):
        # An explicit memory specification must not accidentally expand to
        # every high-value combat card in a large general-purpose whitelist.
        return frozenset(t.name for t in self.targets) if self.targets else self.white - self.black

    @cached_property
    def core(self):
        if self.making:
            return (self.requested | names((self.bridge,))) - self.black
        pair = (NATIONAL, self.combo) if self.combo else ()
        return (names(ENGINES.get(self.career, ()) + pair) | self.white) - self.black

    def matches(self, card):
        return any(t.name == card.name and t.matches(card.upgraded) for t in self.targets) if self.targets else card.name in self.requested

    def exchange_version(self, name):
        """An exchange inherits the source upgrade, not the offer's artwork."""
        if not self.making:
            return None
        variants = {t.upgrade for t in self.targets if t.name == name}
        if variants == {"upgraded"}:
            return True
        if variants == {"base"}:
            return False
        return None

    def exchange_offers(self, offers, sources, *, held=()):
        # A source is an eligible old card, already filtered for protection.
        result = []
        for card in offers:
            allowed = sources
            if card.name in self.limited or (card.facts and card.facts.unique):
                old = [c for c in held if c.name == card.name]
                if old:
                    allowed = old
            required = self.exchange_version(card.name)
            available = any(c.name != "眠気" and c.upgraded is required for c in allowed)
            result.append(Card(card.name, required if available else None))
        return result

    def budget(self, day):
        # The no-stamina class branch costs no HP. Keep the 5 HP reserve
        # unless that branch is intended and the class is still ahead.
        if day == 5 and self.route == "side":
            return 13
        reserve = OUTING_BUDGET.get(day)
        return reserve - 5 if reserve and self.change_class else reserve

    @property
    def change_class(self):
        return self.route in ("ss", "side")

    def course_reserve(self, day):
        # Before a guaranteed chance to recover, keep enough stamina for
        # the next normal lesson and a conventional class where possible.
        return (6 if self.change_class else 11) if day in (2, 9) else 0

    def trouble_class(self, day, hp, needs=Needs()):
        """Choose a change in the early class, avoid an extra later 眠気.

        Day 6 can give a skill without consuming the fourth donor that
        the exams might otherwise remove. The ordinary options on days
        10 and 17 already change a card. Leave 8 HP after the 5 HP cost.
        """
        if day in (10, 17) and self.star_need(day, needs):
            return True
        if self.route == "side" and day in (6, 10, 17):
            return hp is None or hp < 13
        if hp is not None and hp < (11 if day in (3, 10, 17) else 5):
            return True
        return self.change_class

    def reserve_refresh(self, day):
        """Keep an escape from a row whose targets all need other donors."""
        if self.route == "score" and day < 10:
            return 1
        if not self.making or not any(t.upgrade != "any" for t in self.targets):
            return 0
        return int(day <= 10) + int(day <= 17)

    def reserve(self, day):
        # Four removal visits cost 100/125/150/175 P. Deduct just the
        # guaranteed +30 per remaining lesson. HP can force an outing in
        # place of a future supply. Do not assume extra support income.
        return {5: 330, 12: 265, 16: 145}.get(day, 0) if self.route == "side" else 0

    def need_supply(self, day, points):
        # Three visits after day 8, two after day 14. A confirmed +80 now
        # is worth more than planning to earn it after the next exam.
        return self.route == "side" and points is not None and points < {8: 330, 14: 265}.get(day, 0)

    def save_donors(self, day, eligible):
        """Leave enough known exchange sources until the last class.

        Only count positively verified, removable tiles from one view. No
        speculative supply gains, duplicate counts from overlapping pages
        or assumptions that the next exchange will give a disposable card.
        """
        if day is None or day >= 17:
            return False
        donors = [c for c in eligible if c.name != "眠気" and c.name not in self.limited]
        basics = sum(c.facts.rarity == "N" and "基本" in c.name for c in donors if c.facts)
        auto = min(basics, 2 * sum(day < exam for exam in (7, 13)))
        changes = sum(day < lesson for lesson in (10, 17)) + int(day < 6 and self.change_class)
        return len(donors) <= auto + changes

    def missing_goals(self, counts):
        # Keep unclassified skills neutral. A partial scan can establish
        # presence but cannot establish absence. Don't count supports/idols.
        pool = names(RELATED.get(self.career, "").split())
        missing = {name for name in self.core if counts.get(name) == 0 and name in CARDS and CARDS[name].origin == "none"}
        return len(missing & pool), sum(CARDS[name].plan == 1 for name in missing - pool)

    @staticmethod
    def ready_for_guidance(day, distinct):
        return day in (12, 19) and distinct >= (2 if day == 12 else 1)

    def star_need(self, day, needs):
        """Extra acquisitions worth pursuing today at base star rates.

        Save one opportunity for each remaining class (and day 16 from
        day 14). Re-read after the lesson rather than presuming an SP,
        a friendship bonus or a support proc. Don't spend the reservation.
        """
        if not self.star_first or needs.stars is None or not needs.to_use:
            return 0
        # Target, minimum remaining public-lesson stars, later acquisitions.
        days = {5: (150, 0, 1), 8: (300, 25, 1), 10: (300, 5, 0), 14: (550, 25, 2), 16: (550, 5, 1), 17: (550, 5, 0)}
        if day not in days:
            return 0
        goal, lesson, later = days[day]
        required = (goal - needs.stars - lesson + 9) // 10
        return max(0, min(needs.to_use, required) - later)

    def prefer_sleep(self, day, needs):
        if needs.to_use == 0:
            return False
        urgent = self.star_need(day, needs)
        if urgent:
            return urgent >= 3 or (self.route == "side" and urgent >= 2 and needs.to_use >= 3)
        if day == 5 and (self.route in ("ss", "score") or needs.at_risk):
            return needs.stars is None or needs.stars < 150
        if day == 8 and (needs.related > needs.general or (needs.to_use or 0) >= 10):
            return True
        if day in (14, 16) and needs.to_use is not None:
            return needs.to_use >= (3 if day == 14 else 2)
        return self.route == "ss"

    def activity(self, day, hp=None, *, guidance=False, guided=False, needs=Needs()):
        if not 1 <= day <= len(DEFAULT_DAYS):
            raise ValueError("选拔日数应为 1 至 20")
        cost = self.budget(day)
        if cost and hp is None:
            raise ValueError("尚未读清选拔体力")
        if cost and hp < cost:
            return "outing"
        urgent = self.star_need(day, needs)
        if day == 5:
            return "shop" if self.route == "side" and not needs.at_risk and not urgent else "outing"
        if day in (8, 14, 16) and urgent:
            return "outing" if urgent >= 2 else "supply"
        if self.need_supply(day, needs.points):
            return "supply"
        left = needs.to_use
        if day == 8:
            if needs.general > 0 and needs.general >= needs.related:
                return "supply"
            if needs.related or (left is not None and left >= 10):
                return "outing"
        if day == 16:
            # One lesson (+5 or better) remains. When within one outing's
            # three base grants, a side memory favors its fourth removal.
            if self.route == "side" and (needs.stars is None or needs.stars >= 515 or (needs.points is not None and needs.points >= 295)):
                return "shop"
            if self.route == "score" and needs.stars is not None and needs.stars >= 545:
                return "shop"
            if self.route == "ss" and needs.stars is not None and needs.stars >= 535 and left is not None and left > 1:
                return "supply"
        if day in (14, 16) and left is not None:
            # Count an intended no-stamina class only once. The 14th has
            # another acquisition opportunity on the 16th.
            left = max(0, left - int(self.route == "ss"))
            if left >= (3 if day == 14 else 2):
                return "outing"
            if day == 16 and (left == 0 or self.route == "side"):
                return "shop"
            return "supply"
        if day == 16 and self.route in ("score", "side"):
            return "shop"
        if day in (12, 19):
            # Only visit guidance for an actual configured custom purchase.
            if guidance and not guided and (self.route != "side" or day == 19):
                return "guidance"
            return "shop"
        return DEFAULT_DAYS[day - 1]

    def rate(self, card, owned=None, *, day=1, exchange=False):
        """Higher is better. Counts with no entry are unknown, never proof of zero."""
        name, facts = card.name, card.facts
        copies = (owned or {}).get(name)
        repeated = bool(copies)
        if name in self.black:
            return Rating(-1000, "黑名单")
        if not facts:
            return Rating(-160, "未确认牌名")
        if name == "眠気":
            return Rating(-120, "麻烦牌")
        if repeated and name in self.limited and not exchange:
            return Rating(-300, "已有自定义限一牌")
        if repeated and facts.unique and not exchange:
            return Rating(-220, "已有不可重复牌")
        if facts.plan not in (1, PLANS.get(self.career, facts.plan)):
            # A saved or skipped idol can disagree with the active preset.
            # Keep the one-use tie break on a mandatory all-mismatch row.
            return Rating(-150 + 10 * card.once - 20 * repeated, "其他类型")
        if self.making:
            return self._memory_rating(card, repeated, exchange, day)
        pair = {NATIONAL, self.combo} if self.combo else set()
        engine = name in self.core
        if repeated and not card.once:
            return Rating(-70, "已有循环牌")
        if name in pair and not repeated:
            partner = self.combo if name == NATIONAL else NATIONAL
            if (owned or {}).get(partner):
                return Rating(500, f"补齐国民与{self.combo}", True, True)
            return Rating(400, "国民配合组件", True, True)
        if engine and not repeated:
            if not card.once and name in self.white and name not in names(ENGINES.get(self.career, ())):
                return Rating(190, "白名单循环备选", True)
            bonus = 18 if day <= 6 and card.upgraded else 0
            return Rating((365 if name in self.white else 345) + bonus, "白名单核心" if name in self.white else "职业核心", True, True)
        useful = name in names(SUPPORT.get(self.career, ())) or name in SHARED
        if card.once:
            if day <= 6 and not repeated and card.upgraded and facts.rarity == "SSR" and name != NATIONAL:
                return Rating(260 if useful else 205, "首考已强化一次性彩牌", True, useful)
            weight = 214 if useful else 140
            weight += 28 * facts.extra + 8 * (card.upgraded is True) - 42 * repeated
            if name == NATIONAL and not self.combo:
                weight -= 60
            return Rating(weight, "一次性配套牌" if useful else "一次性填充", useful or facts.extra, useful and not repeated)
        return Rating(20 + 10 * facts.extra, "非核心循环牌")

    def _memory_rating(self, card, repeated, exchange, day):
        name, facts = card.name, card.facts
        if name in self.requested:
            if self.matches(card):
                if repeated and exchange:
                    return Rating(146 if card.once else 130, "先换缺少的目标，减少同名换入", bool(card.once))
                if repeated:
                    return Rating(235 if card.once else 100, "同名一次性目标可叠" if card.once else "目标已持有", bool(card.once))
                return Rating(520, "符合做卡目标", True, True)
            # Upgrading a base acquisition later does not erase its history.
            return Rating(-65, "目标强化状态未确认" if card.upgraded is None else "目标版本不符")
        if name == self.bridge and not repeated and day < 19:
            return Rating(302, "选拔过渡打分牌", True, day < 13)
        if facts.origin == "idol":
            return Rating(250, "固有牌", True)
        if repeated and not card.once:
            return Rating(-55, "重复循环牌")
        if facts.low_r:
            weight = 130 + 87 * card.once - 32 * repeated
            return Rating(
                weight,
                "低等级一次性蓝牌" if card.once else "低等级循环蓝牌",
                bool(card.once),
                self.route == "ss" and not repeated and bool(card.once),
            )
        if facts.conversion and card.once and not repeated:
            # A skill switch can be turned off manually before the main
            # round. Never count it as already gone from the qualifier deck.
            return Rating(178, "一次性切换牌，本战前可手动切回", True)
        if facts.rarity == "R":
            penalty = 35 if card.upgraded is True and self.route != "main" else 0
            return Rating(
                92 + 79 * card.once - penalty - 15 * repeated,
                "一次性蓝牌" if card.once else "循环蓝牌填充",
                bool(card.once) and (self.route in ("main", "ss") or not repeated),
            )
        # Avoid broadening the memory pool with arbitrary golds. SSS main
        # runs may carry single-use scoring support when it fits the build.
        if self.route == "main" and card.once and (name in self.white or name in SHARED or name in names(SUPPORT.get(self.career, ()))):
            return Rating(188, "主卡一次性打分辅助", True)
        if self.route == "ss" and facts.rarity == "SSR" and card.upgraded is True and card.once:
            return Rating(106, "已强化的一次性彩牌")
        if repeated and card.once:
            return Rating(96, "不新增同名种类")
        return Rating(18 if card.once else -30, "非目标金彩牌" if card.once else "非目标循环牌")

    def last_supply(self, day):
        return day == 16 and self.route in ("ss", "main")

    def choose(
        self, offers, owned=None, *, day=1, refresh=0, remove=0, attempts=0, optional=False, exchange=False, held=(), needs_source=False
    ):
        """Decide only actions the caller has evidenced on the current page."""
        if not offers:
            return Decision("wait", None, "候选未确认")
        indices = [
            i
            for i, c in enumerate(offers)
            if not exchange or self.exchange_version(c.name) is None or c.upgraded is self.exchange_version(c.name)
        ]
        if not indices:
            if refresh and attempts < 3:
                return Decision("refresh", None, "换出牌没有目标所需的强化版本")
            return Decision("wait", None, "没有符合目标强化版本的换出牌")
        # Only a confirmed copy of the requested variant satisfies a goal.
        # This affects exchange ranking, never the single-copy check or
        # permissions to consume a protected card.
        ranking_counts = dict(owned or {})
        if exchange and self.making and held:
            for card in offers:
                required = self.exchange_version(card.name)
                if required is None:
                    continue
                existing = [old for old in held if old.name == card.name]
                if existing and all(old.upgraded is not None and old.upgraded is not required for old in existing):
                    ranking_counts.pop(card.name, None)
        ratings = [self.rate(c, ranking_counts, day=day, exchange=exchange) for c in offers]

        def order(i):
            card = offers[i]
            # A compulsory row may be entirely blacklisted. Break even that
            # tie by the effect on the next draw cycle, not the screen slot.
            return (
                ratings[i].value,
                card.once is True,
                not (owned or {}).get(card.name),
                bool(card.facts and card.facts.extra),
                card.upgraded is True,
                -i,
            )

        best = max(indices, key=order)
        top = ratings[best]
        if top.keep:
            return Decision("take", best, top.reason)
        blocked = [i for i, card in enumerate(offers) if card.name in self.black]
        if blocked and remove and not exchange:
            return Decision("remove", blocked[0], "除去黑名单候选")
        # Do not burn every redraw on day one. Prefer replacing one bad pool
        # of golds to rolling a safe, known single-use card into unknowns.
        cap = 1 if exchange or day <= 6 else 2 if day <= 13 else 3
        # Saving the final redraw for a change is pointless if the only
        # cards we have seen are protected. Try to secure a source here.
        seek_source = needs_source and not exchange and self.last_supply(day)
        reserve = 0 if seek_source or len(blocked) == len(offers) else self.reserve_refresh(day)
        if refresh > reserve and attempts < cap and (self.making or top.value < 140 or day >= 14):
            if seek_source:
                return Decision("refresh", None, "第 17 天仍需换牌，尝试补一张能换出的素材")
            return Decision("refresh", None, f"重抽以避开{top.reason}")
        if optional:
            return Decision("skip", None, f"放弃可选的{top.reason}")
        return Decision("take", best, "必领择优 · " + top.reason)

    def discard(self, card, copies=1, *, replacement=False, exchange=False):
        """Return a rank for deletion/exchange, or None for a protected card."""
        name, facts = card.name, card.facts
        if not facts or facts.origin == "idol" or (exchange and name == "眠気"):
            return None
        # A count of two does not prove there is a spare copy of the
        # requested version. Do not sacrifice the only base or '+'.
        if self.exchange_version(name) is not None:
            return None
        if name in self.limited:
            return 400 if copies > 1 else None
        if name in self.core or (name in self.white and not replacement):
            return None
        if facts.rarity == "N":
            if exchange and "基本" in name and card.upgraded is True:
                return 340
            return 320 if not card.once else 300 if name == "眠気" else 310
        if name in self.black:
            return 200 + 10 * (not card.once)
        if facts.rarity == "R":
            if self.making and facts.low_r and card.once:
                return 65 if exchange else None
            return 100 + 35 * (not card.once) + 20 * (copies > 1) + 10 * (self.making and not facts.low_r)
        # Never expand permission to delete a gold. Only the exchange
        # caller supplies an explicit replacement list.
        if replacement and facts.rarity in ("SR", "SSR"):
            return 10 * (facts.rarity == "SR") + 5 * (not card.once)
        return None

    def can_strengthen(self, card):
        if not self.making or not any(t.upgrade == "base" for t in self.targets):
            return True
        return bool(card.facts and self.exchange_version(card.name) is not False)

    def strengthen(self, card):
        if not card.facts or card.name in self.black:
            return -100
        if self.making and self.targets:
            same = [t for t in self.targets if t.name == card.name]
            if same:
                return 500 if any(t.upgrade != "base" for t in same) else -200
            if card.facts.low_r:
                return 185
            if card.name != self.bridge:
                return 0
        return 350 if card.name in self.core else 120 if card.once else 30

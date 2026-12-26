"""エージェント／統合出力が `docs/output-schema.md` に準拠しているか検証する。

使用例:
  python3 scripts/validate_output.py output.md --type pedigree
  python3 scripts/validate_output.py integrated.md --type integrated
  python3 scripts/validate_output.py output.md            # ヘッダから自動判別

非ゼロ終了コード = スキーマ違反あり。CI と Slack bot orchestrator から呼ぶ想定。
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

REQUIRED_SECTIONS: dict[str, list[str]] = {
    "pedigree": [
        "全頭評価サマリ",
        "詳細評価",
        "自由記述",
    ],
    "track": [
        "全頭評価サマリ",
        "想定ペース全体像",
        "詳細評価",
    ],
    "race-context": [
        "全頭の展開恩恵度",
        "有利不利マトリクス",
        "観察すべき次のデータポイント",
    ],
    "macro-scout": [
        "天候・馬場予想",
        "当日の馬場発表",
        "オッズ",
        "馬体重",
        "周辺重賞",
        "判定の前提となる重要トリガー",
    ],
    "devils": [
        "本命論の要約",
        "全頭評価サマリ横断レビュー",
        "弱点",
        "外れるシナリオ",
        "データソースの限界",
        "全頭への補正提案",
        "結論",
    ],
    "integrated": [
        "データ取得状況",
        "エージェント別結論サマリ",
        "全頭評価サマリ",
        "統合判断",
        "想定ペース・展開",
        "買い目",
        "リスクと反証条件",
        "次に観察すべきデータ",
    ],
}

REQUIRED_COLUMNS: dict[str, list[str]] = {
    "pedigree": [
        "馬番", "馬名", "父", "母父", "同条件父系勝率", "強気度", "確信度", "キー論点",
    ],
    "track": [
        "馬番", "馬名", "同条件勝率", "持ち時計", "想定脚質", "想定位置取り",
        "コース適性", "騎手", "騎手当該コース勝率", "コンビ/乗替", "強気度", "確信度",
    ],
    "race-context": [
        "馬番", "馬名", "想定脚質", "想定位置取り",
        "展開恩恵度", "強気度", "確信度",
    ],
    "macro-scout": ["馬番", "馬名", "単勝", "人気", "前日比"],
    "devils": ["馬番", "馬名", "devils 補正", "補正理由"],
    "integrated": [
        "馬番", "馬名", "想定人気", "pedigree", "track",
        "race-context", "devils", "総合", "選定",
    ],
}

# 統合出力の選定記号値域
SELECTION_TOKENS = {"◎", "○", "▲", "△", "▽", "-", "—"}


@dataclass
class Violation:
    severity: str  # "error" | "warn"
    message: str

    def format(self) -> str:
        tag = "ERROR" if self.severity == "error" else "WARN "
        return f"[{tag}] {self.message}"


@dataclass
class ValidationResult:
    target_type: str
    violations: list[Violation] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(v.severity == "error" for v in self.violations)


def detect_type(text: str) -> str | None:
    """ヘッダ `## <agent> — race(s):` または `# レース予想:` から型を判別。"""
    m = re.search(r"^##\s+([a-z\-]+)\s*[—\-–]+\s*races?:", text, re.MULTILINE)
    if m:
        name = m.group(1)
        if name == "pedigree-analyst":
            return "pedigree"
        if name == "track-analyst":
            return "track"
        if name == "race-context-analyst":
            return "race-context"
        if name == "macro-scout":
            return "macro-scout"
        if name == "devils-advocate":
            return "devils"
    if re.search(r"^#\s+レース予想:", text, re.MULTILINE):
        return "integrated"
    return None


def _check_sections(text: str, required: list[str]) -> list[Violation]:
    """必須セクションが（見出し or 太字 or 表頭文字列で）登場するか確認。"""
    out: list[Violation] = []
    for section in required:
        # `### 全頭評価...` / `**全頭評価...**` / 平文どれでも検出する
        pattern = re.escape(section)
        if not re.search(pattern, text):
            out.append(Violation("error", f"必須セクション欠落: {section}"))
    return out


def _check_table_columns(text: str, required: list[str]) -> list[Violation]:
    """少なくとも1つの表ヘッダ行に必須カラムがすべて含まれているか確認。"""
    out: list[Violation] = []
    table_headers = re.findall(r"^\|(.+)\|\s*$", text, re.MULTILINE)
    if not table_headers:
        out.append(Violation("error", "表が1つも見つからない"))
        return out

    for missing_check_col in required:
        # どこかの表ヘッダにそのカラムが含まれていれば OK
        found = any(missing_check_col in h for h in table_headers)
        if not found:
            out.append(Violation("error", f"必須カラム欠落: {missing_check_col}"))
    return out


def _iter_tables(text: str):
    """Markdown 表を (ヘッダ列リスト, データ行リスト) で列挙する。"""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        is_header = (
            line.startswith("|")
            and i + 1 < len(lines)
            and re.match(r"^\s*\|[\s:\-|]+\|\s*$", lines[i + 1])
        )
        if not is_header:
            i += 1
            continue
        header = [h.strip() for h in line.strip("|").split("|")]
        rows: list[list[str]] = []
        j = i + 2
        while j < len(lines) and lines[j].strip().startswith("|"):
            rows.append([c.strip() for c in lines[j].strip().strip("|").split("|")])
            j += 1
        yield header, rows
        i = j


# 強気度系の値（-5〜+5）を持つカラム名。位置を特定してそのセルだけ検査する
# （旧実装は表中の全数値を拾い、馬番 6-10 を強気度と誤認する偽陽性があった）
_BULLISH_COLUMNS = (
    "強気度", "devils 補正", "総合", "pedigree", "track", "race-context", "devils",
)


def _cell_int(cell: str) -> int | None:
    m = re.fullmatch(r"\*{0,2}([+\-±]?\d+)\*{0,2}", cell.strip())
    return int(m.group(1).replace("±", "")) if m else None


def _check_value_ranges(text: str) -> list[Violation]:
    """強気度・確信度・選定記号の値域を、カラム位置を特定した上で確認。"""
    out: list[Violation] = []
    for header, rows in _iter_tables(text):
        bull_idx = [
            i for i, h in enumerate(header)
            if any(h == c or h.startswith(c + "（") for c in _BULLISH_COLUMNS)
        ]
        conf_idx = [i for i, h in enumerate(header) if h.startswith("確信度")]
        for row in rows:
            for i in bull_idx:
                if i < len(row) and (n := _cell_int(row[i])) is not None and not -5 <= n <= 5:
                    out.append(Violation("warn", f"強気度らしき値が値域外: {n}（-5〜+5）"))
            for i in conf_idx:
                if i < len(row) and (n := _cell_int(row[i])) is not None and not 1 <= n <= 5:
                    out.append(Violation("warn", f"確信度が値域外: {n}（1〜5）"))

    # 選定記号
    sel_matches = re.findall(r"\|\s*([◎○▲△▽\-—])\s*\|", text)
    for s in sel_matches:
        if s not in SELECTION_TOKENS:
            out.append(Violation("warn", f"選定記号が値域外: {s}"))
    return out


def _check_header_datetime(text: str, target_type: str) -> list[Violation]:
    """共通ヘッダの取得日時（schema §2）。時刻の幻覚記入を防ぐ第一歩として存在を確認。"""
    out: list[Violation] = []
    if re.search(r"取得日時[:：]\s*\d{4}-\d{2}-\d{2}\s+\d{1,2}:\d{2}", text):
        return out
    severity = "warn" if target_type == "integrated" else "error"
    out.append(Violation(
        severity,
        "共通ヘッダの「取得日時: YYYY-MM-DD HH:MM JST」が無い"
        "（`TZ=Asia/Tokyo date '+%Y-%m-%d %H:%M JST'` を実行して転記。schema §2）",
    ))
    return out


def _check_n_zero_fabrication(text: str) -> list[Violation]:
    """N=0 と書きながら具体的な勝率を記載している捏造パターンを検出（N=0 縮退規約違反）。"""
    out: list[Violation] = []
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*%\s*[\(（]\s*N\s*=\s*0", text):
        out.append(Violation(
            "warn",
            f"N=0 なのに具体的勝率 {m.group(1)}% が記載されている"
            "（サンプル0件の勝率は捏造。N=0 縮退規約 / schema §6）",
        ))
    return out[:3]


def _check_integrated_betting(text: str) -> list[Violation]:
    """統合出力の買い目セクションで、予算指定時に合計欄があるか緩く確認。"""
    out: list[Violation] = []
    if "買い目" not in text:
        return out
    # 予算指定の痕跡: `XXXX円` がセクション見出し近辺にあれば
    if re.search(r"買い目.*\d{3,5}\s*円", text):
        if "**合計**" not in text and "合計" not in text:
            out.append(Violation(
                "warn",
                "買い目セクションに予算指定の痕跡があるが「合計」欄が見当たらない",
            ))
    return out


def _check_bets_scoreable(text: str) -> list[Violation]:
    """券種見出し（### ワイド 等）の下に表があるのに採点器が1点も読めなければ error [2026秋華賞反省]。

    読めない買い目は機械採点されず、校正の母集団から黙って落ちる。表は output-schema §4 の
    「| 買い目 | 推定オッズ | 投資額 | 想定払戻 |」形式（列見出しに「買い目」と「投資額」）で書く。
    """
    from score_prediction import _BET_WORDS, parse_bets  # 循環 import 回避のため遅延

    idx = text.find("## 買い目")
    if idx < 0:
        return []
    section = text[idx:]
    end = re.search(r"^## (?!買い目)", section, re.MULTILINE)
    if end:
        section = section[: end.start()]
    has_bet_table = False
    current_is_bet = False
    for line in section.splitlines():
        if line.startswith("#"):
            current_is_bet = any(w in line for w in _BET_WORDS)
        elif current_is_bet and line.strip().startswith("|"):
            has_bet_table = True
            break
    if has_bet_table and not parse_bets(text):
        return [Violation(
            "error",
            "買い目表を採点器（score_prediction.py）が1点も読めない。列見出しを"
            "「| 買い目 | 推定オッズ | 投資額 | 想定払戻 |」にし、投資額は「100 円」と書く [2026秋華賞反省]",
        )]
    return []


def _check_failure_markers(text: str) -> list[Violation]:
    """データ取得失敗の明示（空欄禁止）を緩く確認。空のセル（| | や | |）が多すぎる場合に警告。"""
    out: list[Violation] = []
    empty_cells = len(re.findall(r"\|\s{2,}\|", text))
    if empty_cells > 5:
        out.append(Violation(
            "warn",
            f"空セルらしき箇所が {empty_cells} 個。「取得失敗」「N=不明」等で明示推奨",
        ))
    return out


# --------------------------------------------------------------------------- #
# 分析的落とし穴の検出（2026 日本ダービー大外しの反省から追加）
# スキーマ(構造)ではなく、過去に大外しした「中身/プロセス」の典型を warn で拾う。
# heuristic ゆえ severity は warn（--strict で失敗扱いにできる）。
# 各チェックは対象テキストに該当文脈が無ければ no-op。
# --------------------------------------------------------------------------- #
_EXEMPTION_WORDS = (
    "休み明け", "ぶっつけ", "展開不利", "展開待ち", "距離不適", "距離延長",
    "出遅れ", "度外視", "位置取り", "割引", "不利", "トリップ",
)
_ALT_PACE_WORDS = (
    "代替隊列", "別馬が逃げ", "2パターン", "２パターン", "2シナリオ", "２シナリオ",
    "シナリオ", "に振れれば", "に振れると", "崩れた場合", "崩れれば", "もう一方",
)
_LIGHT_WORDS = ("軽い", "小柄", "非力", "体が細", "細い", "馬体不安", "体重不安", "華奢")
_SINGLE_AXIS_WORDS = ("軸1頭", "軸１頭", "1頭ながし", "１頭ながし", "1頭流し", "一頭軸", "軸ながし")
_HEDGE_WORDS = ("軸2頭", "軸２頭", "2頭軸", "フォーメーション", "ボックス", "押さえ", "保険")
_OPEN_RACE_WORDS = ("1強不在", "一強不在", "妙味レース", "勝ち切れない", "勝ち味", "複勝圏の堅さ", "展開待ち")


def _check_pace_scenarios(text: str) -> list[Violation]:
    """想定ペースが単一前提で、代替隊列/2シナリオの記載が無い場合に warn。"""
    out: list[Violation] = []
    if "ペース" not in text and "展開" not in text:
        return out
    if not any(w in text for w in _ALT_PACE_WORDS):
        out.append(Violation(
            "warn",
            "想定ペースが単一前提の可能性。2シナリオ(確信度付き)＋代替隊列"
            "(本命逃げ馬が控える/別馬が逃げる)を併記推奨 [2026ダービー反省]",
        ))
    return out


def _check_cut_exemption(text: str) -> list[Violation]:
    """前走着順を理由に強い消しをしている行に、免責チェックの語が無ければ warn（行単位）。"""
    out: list[Violation] = []
    for line in text.splitlines():
        if "着" not in line:
            continue
        strong_cut = ("消し" in line) or bool(re.search(r"(?<![0-9])-\s*[345](?=\s*\||\s|$)", line))
        if strong_cut and re.search(r"\d+\s*着", line) and not any(w in line for w in _EXEMPTION_WORDS):
            out.append(Violation(
                "warn",
                f"消し評価が前走着順依存の可能性: 「{line.strip()[:36]}…」"
                "免責(休み明け/展開不利/距離不適/出遅れ)を確認 [2026ダービー反省]",
            ))
    return out[:3]  # 多すぎる時は先頭3件に絞る


# ペース・隊列の言及検査に使う語彙 [2026オールカマー反省]
_PACE_WORDS = ("ペース", "展開", "隊列", "Sl", "Hi", "スロー", "ハイペース")
_FRONT_RUNNER_WORDS = ("逃げ", "ハナ", "先行", "番手", "通過順", "コーナー順")


def _check_single_axis(text: str) -> list[Violation]:
    """『1強不在/妙味/勝ち切れない軸』と自認しつつ軸1頭流しに依存していれば warn。"""
    out: list[Violation] = []
    if "買い目" not in text:
        return out
    if (
        any(w in text for w in _OPEN_RACE_WORDS)
        and any(w in text for w in _SINGLE_AXIS_WORDS)
        and not any(w in text for w in _HEDGE_WORDS)
    ):
        out.append(Violation(
            "warn",
            "『1強不在/妙味/勝ち切れない軸』と自認しつつ軸1頭流しに依存。"
            "軸を割る(2頭軸/フォーメーション)or人気サイドへの押さえを検討 [2026ダービー反省]",
        ))
    return out


def _check_weight_threshold(text: str) -> list[Violation]:
    """馬体重 460kg 以上を『軽い/小柄/不安』と減点していれば warn（閾値は460切り）。"""
    out: list[Violation] = []
    # 体重表記は "466(+8)" / "448kg" 等。斤量(57.0)誤検出を避け kg/キロ/括弧を要求。
    for m in re.finditer(r"(4[6-9]\d|5\d\d)\s*(?:kg|キロ|[\(（])", text):
        w = int(m.group(1))
        window = text[max(0, m.start() - 20): m.end() + 20]
        if any(lw in window for lw in _LIGHT_WORDS):
            out.append(Violation(
                "warn",
                f"馬体重{w}kgを『軽い/小柄/不安』扱いの可能性。タフコース不安の閾値は"
                "460kg切り(tokyo-2400 §4)。460以上で減点しない [2026ダービー反省]",
            ))
            break
    return out


def _check_marked_horse_in_bets(text: str) -> list[Violation]:
    """印(◎○▲△▽)を付けた馬が買い目に1点も含まれなければ warn [2026セントライト記念反省]。"""
    out: list[Violation] = []
    if "買い目" not in text:
        return out
    marked: dict[int, str] = {}
    for header, rows in _iter_tables(text):
        if "選定" not in header or "馬番" not in header:
            continue
        i_no, i_sel = header.index("馬番"), header.index("選定")
        for row in rows:
            if len(row) <= max(i_no, i_sel):
                continue
            m = re.fullmatch(r"\d+", row[i_no].strip("* "))
            sel = row[i_sel].strip("* ")
            if m and sel and sel[0] in SELECTION_TOKENS and sel[0] != "-":
                marked[int(m.group())] = sel[0]
        if marked:
            break
    if not marked:
        return out
    # 買い目セクション以降の表から、組合せセルに現れる馬番を集める
    idx = text.find("## 買い目")
    bet_nums: set[int] = set()
    for header, rows in _iter_tables(text[idx:] if idx >= 0 else text):
        if not any("買い目" in h or "組合せ" in h or "組み合わせ" in h for h in header):
            continue
        for row in rows:
            if not row or "合計" in row[0]:
                continue
            for combo in re.findall(r"\d+(?:-\d+)+", row[0]):
                bet_nums.update(int(n) for n in combo.split("-"))
    if not bet_nums:
        return out
    missing = {n: s for n, s in marked.items() if n not in bet_nums}
    if missing:
        desc = " / ".join(f"{s}{n}" for n, s in sorted(missing.items()))
        out.append(Violation(
            "warn",
            f"印を付けたのに買い目に1点も入っていない馬: {desc}。"
            "EV が◎を上回るなら買い目に入れる。外すなら EV 再計算を明示"
            "（『的中率優先』『予算都合』は理由にならない）[2026セントライト記念反省]",
        ))
    return out


def _check_marked_horse_only_in_trio(text: str) -> list[Violation]:
    """2頭券（ワイド等）を買っているのに、印馬が三連系の組合せにしか入っていなければ warn。

    三連複1点（的中確率1%未満）だけで「買い目に入れた」ことにすると、ゲート7(a)は形式上
    満たすが実質は入っていない [2026凱旋門賞反省: 初版は▽7を三連複1点のみ→0円、
    改訂でワイド◎-7を足して2着激走を拾い回収率256%]。
    """
    out: list[Violation] = []
    if "買い目" not in text:
        return out
    marked: dict[int, str] = {}
    for header, rows in _iter_tables(text):
        if "選定" not in header or "馬番" not in header:
            continue
        i_no, i_sel = header.index("馬番"), header.index("選定")
        for row in rows:
            if len(row) <= max(i_no, i_sel):
                continue
            m = re.fullmatch(r"\d+", row[i_no].strip("* "))
            sel = row[i_sel].strip("* ")
            if m and sel and sel[0] in SELECTION_TOKENS and sel[0] != "-":
                marked[int(m.group())] = sel[0]
        if marked:
            break
    if not marked:
        return out
    idx = text.find("## 買い目")
    in_pair: set[int] = set()
    in_trio: set[int] = set()
    for header, rows in _iter_tables(text[idx:] if idx >= 0 else text):
        if not any("買い目" in h or "組合せ" in h or "組み合わせ" in h for h in header):
            continue
        for row in rows:
            if not row or "合計" in row[0]:
                continue
            for combo in re.findall(r"\d+(?:-\d+)+", row[0]):
                nums = {int(n) for n in combo.split("-")}
                (in_pair if len(nums) == 2 else in_trio).update(nums)
    if not in_pair:
        return out  # 三連系のみの買い方はユーザー選択なので対象外
    trio_only = {n: s for n, s in marked.items() if n in in_trio and n not in in_pair}
    if trio_only:
        desc = " / ".join(f"{s}{n}" for n, s in sorted(trio_only.items()))
        out.append(Violation(
            "warn",
            f"印馬が三連系の組合せにしか入っていない: {desc}。2頭券を買うなら"
            "◎との2頭券で最低1点持つ（三連系1点は実質入っていないのと同じ）[2026凱旋門賞反省]",
        ))
    return out


def _integrated_confidence(text: str) -> int | None:
    """統合判断セクションの「確信度: N」を読む。無ければ None。"""
    idx = text.find("## 統合判断")
    if idx < 0:
        return None
    end = re.search(r"^## ", text[idx + 3:], re.MULTILINE)
    sec = text[idx: idx + 3 + end.start()] if end else text[idx:]
    m = re.search(r"確信度[:：]\s*\**\s*(\d)", sec)
    return int(m.group(1)) if m else None


def _check_pairs_all_share_axis(text: str) -> list[Violation]:
    """2頭券の全点が同じ1頭（◎）を含み、統合の確信度が3以下なら warn [2026菊花賞反省]。

    ◎が馬券外になる「全滅シナリオ」を自分で書きながら、保険も◎軸の人気サイド（例: 馬連◎-▲）
    にしたため、◎14着で20点全滅した。◎を含まない2頭券（○-▲ 等）が0点だと、
    ◎が飛ぶシナリオの保険が存在しない。
    """
    out: list[Violation] = []
    if "買い目" not in text:
        return out
    conf = _integrated_confidence(text)
    if conf is None or conf > 3:
        return out
    idx = text.find("## 買い目")
    pairs: list[set[int]] = []
    for header, rows in _iter_tables(text[idx:] if idx >= 0 else text):
        if not any("買い目" in h or "組合せ" in h or "組み合わせ" in h for h in header):
            continue
        for row in rows:
            if not row or "合計" in row[0]:
                continue
            for combo in re.findall(r"\d+(?:-\d+)+", row[0]):
                nums = {int(n) for n in combo.split("-")}
                if len(nums) == 2:
                    pairs.append(nums)
    if len(pairs) < 4:
        return out
    common = set.intersection(*pairs)
    if len(common) == 1:
        axis = next(iter(common))
        out.append(Violation(
            "warn",
            f"2頭券 {len(pairs)} 点すべてが {axis} を含む（確信度 {conf}）。{axis} が馬券外なら全滅。"
            f"◎軸の人気サイド押さえは保険にならない。◎を含まない2頭券（○-▲ 等）を"
            "点数の 10-20% 入れる [2026菊花賞反省]",
        ))
    return out


def _summary_rows(text: str):
    """全頭評価サマリ表を (馬番, 想定人気セル, 総合, 選定, キー論点) で列挙。表が無ければ空。"""
    for header, rows in _iter_tables(text):
        if not all(h in header for h in ("馬番", "総合", "選定", "想定人気")):
            continue
        i_no, i_pop = header.index("馬番"), header.index("想定人気")
        i_total, i_sel = header.index("総合"), header.index("選定")
        i_key = header.index("キー論点") if "キー論点" in header else None
        for row in rows:
            if len(row) <= max(i_no, i_pop, i_total, i_sel):
                continue
            no = _cell_int(row[i_no])
            if no is None:
                continue
            key = row[i_key] if i_key is not None and i_key < len(row) else ""
            yield no, row[i_pop], _cell_int(row[i_total]), row[i_sel].strip("* "), key
        return


def _check_positive_unmarked(text: str) -> list[Violation]:
    """総合が正（+1以上）なのに無印「-」の馬がいれば warn [2026秋華賞反省]。

    「割引（消しではない）」と書いて無印にすると、免責チェック（_check_cut_exemption）は通るが
    実質は消しになる。2026秋華賞: 1 ギャラボーグ（総合+1・GI 2着2回・休み明け）を無印 → 2着。
    """
    # キー論点で EV を再計算して外した馬は対象外（wide-strategy.md §6-5 の1 に沿った除外）
    names = [str(no) for no, _, total, sel, key in _summary_rows(text)
             if total is not None and total >= 1 and sel in ("-", "－", "") and "EV" not in key]
    if not names:
        return []
    return [Violation(
        "warn",
        f"総合が正なのに無印の馬: {', '.join(names)}。割引なら △/▽ を付けて買い目で扱うか、"
        "総合を 0 以下に直して消す理由を書く [2026秋華賞反省]",
    )]


def _check_box_with_heavy_favorite(text: str) -> list[Violation]:
    """◎の想定単勝が 2.0 倍以下なのに、買い目の半数以上が◎を含まなければ warn [2026秋華賞反省]。

    5頭BOX の10点中6点は◎を含まない。◎が連対すると（想定 7割超）その6点はすべて外れになる。
    2026秋華賞: ◎8（1.3倍）が1着、2着は BOX 外の 1 → 馬連 1-8 1,600円を取り逃し。
    """
    from score_prediction import parse_bets  # 循環 import 回避のため遅延

    for no, pop_cell, _, sel, _ in _summary_rows(text):
        if not sel.startswith("◎"):
            continue
        m = re.search(r"[(（]\s*(\d+(?:\.\d+)?)\s*[)）]", pop_cell)
        if not (m and float(m.group(1)) <= 2.0):
            return []
        bets = [b for b in parse_bets(text) if "-" in b.combination]
        without = [b for b in bets if str(no) not in b.combination.split("-")]
        if bets and len(without) * 2 >= len(bets):
            return [Violation(
                "warn",
                f"◎{no}の想定単勝 {m.group(1)} 倍なのに、買い目 {len(bets)} 点中 {len(without)} 点が◎を含まない"
                "（BOX 等）。◎連対時に全部外れる。◎軸流しで相手を広げる案と比較する"
                "（wide-strategy.md §6-5 の7） [2026秋華賞反省]",
            )]
        return []
    return []


def _check_marked_favorite_split_across_bet_types(text: str) -> list[Violation]:
    """印付きの5番人気以内が、2頭券の券種の片方にしか入っていなければ warn [2026マイルCS反省]。

    券種ごとに別の BOX・フォーメーションを組むと、「来るなら上位」と見た馬を馬連だけに、
    「3着内向き」と見た馬をワイドだけに入れがち。2026 マイルCS: △1 エルデナリ（4人気）を
    馬連BOXだけに入れ 1着。ワイド 1-2 1,340円・1-14 890円を取り逃した（天皇賞秋に続き n=2）。
    """
    from score_prediction import parse_bets  # 循環 import 回避のため遅延

    by_type: dict[str, set[int]] = {}
    for b in parse_bets(text):
        nums = b.combination.split("-")
        if len(nums) == 2 and all(n.isdigit() for n in nums):
            by_type.setdefault(b.bet_type, set()).update(int(n) for n in nums)
    if len(by_type) < 2:
        return []
    split: list[str] = []
    for no, pop_cell, _, sel, _ in _summary_rows(text):
        m = re.match(r"\s*(\d+)", pop_cell)
        if not (m and int(m.group(1)) <= 5 and sel[:1] in ("◎", "○", "▲", "△", "▽")):
            continue
        held = sorted(t for t, horses in by_type.items() if no in horses)
        if held and len(held) < len(by_type):
            split.append(f"{sel[0]}{no}（{m.group(1)}人気、{'/'.join(held)} のみ）")
    if not split:
        return []
    return [Violation(
        "warn",
        f"印付きの5番人気以内が券種の片方にしか入っていない: {' / '.join(split)}。"
        "券種で役割を分けず両方に入れる（wide-strategy.md §6-5 の9・10）[2026マイルCS反省]",
    )]


def _check_lower_mark_ahead_in_pairs(text: str) -> list[Violation]:
    """2頭券の対象に、上位の印を外して下位の印（または無印）を入れていれば warn [2026阪神JF反省]。

    BOX・流しの残り枠を「未校正の EV」「売れすぎ」で選ぶと、印の順が買い目で逆転する。
    2026 阪神JF: 馬連6頭BOX の6頭目を ▽15（自前の EV 1.40）にして △5（EV 1.03）を外した。
    5 が2着（馬連 1-5 2,170円）、15 は18着。5 は BOX 内の △12 に直接対戦で先着していた。
    """
    from score_prediction import parse_bets  # 循環 import 回避のため遅延

    order = {"◎": 0, "○": 1, "▲": 2, "△": 3, "▽": 4}
    marks = {no: sel[0] for no, _, _, sel, _ in _summary_rows(text) if sel[:1] in order}
    if not marks:
        return []
    by_type: dict[str, set[int]] = {}
    for b in parse_bets(text):
        nums = b.combination.split("-")
        if len(nums) == 2 and all(n.isdigit() for n in nums):
            by_type.setdefault(b.bet_type, set()).update(int(n) for n in nums)
    out: list[Violation] = []
    for bet_type, held in sorted(by_type.items()):
        left_out = {no: m for no, m in marks.items() if no not in held}
        if not left_out:
            continue
        worst_in = max((order.get(marks.get(no, ""), 5), no) for no in held)
        ahead = sorted(no for no, m in left_out.items() if order[m] < worst_in[0])
        if not ahead:
            continue
        lower = sorted(no for no in held if order.get(marks.get(no, ""), 5) > min(order[left_out[a]] for a in ahead))
        out.append(Violation(
            "warn",
            f"{bet_type}: 上位の印 {' / '.join(left_out[a] + str(a) for a in ahead)} を外して、"
            f"下位の印・無印 {' / '.join(marks.get(n, '無印') + str(n) for n in lower)} を入れている。"
            "2頭券の残り枠は印の順で埋める。価格（未校正 EV）で順を逆転させない"
            "（wide-strategy.md §6-5 の11）[2026阪神JF反省]",
        ))
    return out


def _check_admitted_style_concentration(text: str) -> list[Violation]:
    """買い目の構成馬が同一脚質に偏っていると自分で書いたまま確定していれば warn [2026朝日杯FS反省]。

    脚質の偏りを「意図的」「本線シナリオどおり」で通すと、ペースが逆に振れた時に全点が同時に死ぬ。
    2026 朝日杯FS: 馬連5頭BOX と三連複10点の構成馬 5頭がすべて逃げ・先行。「意図的な偏り」と書いて確定した。
    Sl 55% の想定に対して前半3F 34.5 で流れ、5頭中4頭が 11着以下。20点全滅。
    """
    m = re.search(r"^## 買い目.*?(?=^## |\Z)", text, re.M | re.S)
    if not m:
        return []
    sec = m.group(0)
    pats = [
        r"\d+頭とも[^。\n]{0,12}(逃げ|先行|差し|追込)",
        r"(すべて|全頭|全部)[^。\n]{0,6}(逃げ|先行|差し|追込)",
        r"分散に(は)?なっていない",
        r"意図的な偏り",
    ]
    hits = [mm.group(0) for pat in pats for mm in re.finditer(pat, sec)]
    if not hits:
        return []
    return [Violation(
        "warn",
        f"買い目の脚質の偏りを自認したまま確定している: 「{hits[0]}」。"
        "「意図的な偏り」は例外にならない。反対の脚質を最低1頭入れてから確定する"
        "（wide-strategy.md §6-5 の3、pace-analysis.md §4-8）[2026朝日杯FS反省]",
    )]


def _check_front_runner_named(text: str) -> list[Violation]:
    """逃げ馬候補・隊列への言及が無ければ warn [2026オールカマー反省]。"""
    out: list[Violation] = []
    if "買い目" not in text:
        return out
    if not any(w in text for w in _PACE_WORDS):
        return out
    if not any(w in text for w in _FRONT_RUNNER_WORDS):
        out.append(Violation(
            "warn",
            "ペースに触れているが逃げ馬候補・隊列の記述が無い。時間が無くても"
            "逃げ馬の特定だけは省かない(pace-analysis §4-6)。"
            "重×少頭数×Sl なら逃げ馬を買い目に入れる [2026オールカマー反省]",
        ))
    return out


def _check_analysis_pitfalls(text: str, target_type: str) -> list[Violation]:
    """型に応じた分析的落とし穴チェックを集約。"""
    out: list[Violation] = []
    if target_type in ("integrated", "race-context"):
        out.extend(_check_pace_scenarios(text))
    if target_type in ("integrated", "devils"):
        out.extend(_check_cut_exemption(text))
    if target_type == "integrated":
        out.extend(_check_single_axis(text))
        out.extend(_check_marked_horse_in_bets(text))
        out.extend(_check_marked_horse_only_in_trio(text))
        out.extend(_check_front_runner_named(text))
        out.extend(_check_positive_unmarked(text))
        out.extend(_check_box_with_heavy_favorite(text))
        out.extend(_check_pairs_all_share_axis(text))
        out.extend(_check_marked_favorite_split_across_bet_types(text))
        out.extend(_check_lower_mark_ahead_in_pairs(text))
        out.extend(_check_admitted_style_concentration(text))
    if target_type in ("integrated", "track", "pedigree", "macro-scout"):
        out.extend(_check_weight_threshold(text))
    return out


def validate(text: str, target_type: str | None = None) -> ValidationResult:
    detected = target_type or detect_type(text)
    if detected is None:
        return ValidationResult(
            target_type="unknown",
            violations=[Violation("error", "出力タイプを判別できない（ヘッダ未検出）")],
        )
    if detected not in REQUIRED_SECTIONS:
        return ValidationResult(
            target_type=detected,
            violations=[Violation("error", f"未知のターゲット型: {detected}")],
        )

    result = ValidationResult(target_type=detected)
    result.violations.extend(_check_sections(text, REQUIRED_SECTIONS[detected]))
    result.violations.extend(_check_table_columns(text, REQUIRED_COLUMNS[detected]))
    result.violations.extend(_check_value_ranges(text))
    result.violations.extend(_check_header_datetime(text, detected))
    result.violations.extend(_check_n_zero_fabrication(text))
    result.violations.extend(_check_failure_markers(text))
    if detected == "integrated":
        result.violations.extend(_check_integrated_betting(text))
        result.violations.extend(_check_bets_scoreable(text))
    # 分析的落とし穴（2026ダービー反省）。スキーマ違反とは別レイヤの warn。
    result.violations.extend(_check_analysis_pitfalls(text, detected))
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description="出力スキーマ検証")
    ap.add_argument("file", type=Path, help="検証対象の Markdown ファイル")
    ap.add_argument(
        "--type",
        choices=list(REQUIRED_SECTIONS.keys()),
        help="ターゲット型（省略時はヘッダから自動判別）",
    )
    ap.add_argument("--strict", action="store_true", help="warn も失敗扱い")
    args = ap.parse_args()

    text = args.file.read_text(encoding="utf-8")
    result = validate(text, args.type)

    print(f"target: {result.target_type}")
    if not result.violations:
        print("[OK] スキーマ違反なし")
        return 0

    for v in result.violations:
        print(v.format())

    has_error = any(v.severity == "error" for v in result.violations)
    has_warn = any(v.severity == "warn" for v in result.violations)
    if has_error:
        return 1
    if has_warn and args.strict:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

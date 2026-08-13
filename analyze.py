# -*- coding: utf-8 -*-
"""
第五人格玩家社区舆情分析 (Identity V · Weibo)
================================================
零依赖 (Python 标准库) 的轻量舆情 / 情感分析。

数据: IdentityV-weibo (HuggingFace, CC BY 4.0)
  - 2,012 条《第五人格》官方微博 + 31,869 条玩家评论
  - 字段: text / created_at / reposts_count / comments_count /
          attitudes_count / comments[].text

本脚本做四件事:
  1. 清洗: 去掉 HTML 标签、统计评论量
  2. 互动指标: 每条帖子的评论/转发/点赞、评论率
  3. 情感打分: 基于游戏向中英混合情感词典 (关键词匹配, 零依赖)
  4. 舆情洞察: 整体情感分布 / TOP 吐槽主题词 / 月度情感走势 /
             高互动帖子 / 典型负面评论样例

运行:  python3 analyze.py
可选 LLM 增强: 设置环境变量 OPENAI_API_KEY 后, 脚本会调用
  `llm_classify()` 做细粒度分类 (需 openai 库 + 网络, 默认不启用)。

说明: 词典法为中文短文本粗粒度方案, 用于快速摸清社区情绪走向;
  面试可讲"先用规则词典做 baseline, 再用 LLM 做细分类"的两阶段思路。
"""

import json
import os
import re
import html
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "idv_weibo.jsonl")

# ---------- 情感词典 (游戏社区向, 可迭代扩充) ----------
POS = [
    "喜欢", "好看", "期待", "爱了", "大爱", "牛", "牛逼", "良心", "好玩",
    "有趣", "惊喜", "支持", "买爆", "神作", "封神", "绝了", "好评", "治愈",
    "满分", "上头", "真香", "顶", "赞", "优秀", "厉害", "可爱", "美", "帅",
    "强", "舔", "冲", "入股", "梦泪", "泪目", "感动", "安利",
]
NEG = [
    "bug", "卡", "崩", "闪退", "丑", "氪", "坑", "退游", "退坑", "垃圾",
    "失望", "差评", "劝退", "糊", "寄", "烂", "恶心", "无聊", "敷衍",
    "圈钱", "割韭菜", "骂", "怒", "投诉", "维权", "外挂", "优化差", "建模丑",
    "脸模", "节奏", "魔幻", "离谱", "阴间", "下头", "破防", "气死", "退了",
]
# 加权负面主题 (玩家常见吐槽点) —— 用于 TOP 吐槽词云
TOPIC = {
    "bug/闪退": ["bug", "闪退", "卡", "崩", "优化", "掉线"],
    "氪金/付费": ["氪", "圈钱", "割韭菜", "贵", "骗氪", "氪金"],
    "美术/建模": ["丑", "建模丑", "脸模", "阴间", "辣眼", "审美"],
    "平衡/强度": ["削", "削弱", "平衡", "强度", "超模", "弱势", "op", "数值"],
    "退游/流失": ["退游", "退坑", "退了", "弃", "A了", "跑路", "凉"],
    "节奏/舆情": ["节奏", "魔幻", "离谱", "恶心", "维权", "投诉", "骂"],
}


def clean_text(s: str) -> str:
    if not s:
        return ""
    s = re.sub(r"<[^>]+>", " ", s)          # 去 HTML 标签
    s = html.unescape(s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def score_text(s: str):
    """返回 (pos_hits, neg_hits, label)。"""
    low = s.lower()
    p = sum(low.count(w.lower()) for w in POS)
    n = sum(low.count(w.lower()) for w in NEG)
    if p > n:
        lab = "positive"
    elif n > p:
        lab = "negative"
    else:
        lab = "neutral"
    return p, n, lab


def parse_month(created_at: str):
    # 形如 "Fri Jun 06 18:40:22 +0800 2025"
    m = re.search(
        r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b"
        r"\s+\d{1,2}\s+\d{1,2}:\d{2}:\d{2}\s+\S+\s+(\d{4})",
        created_at or "")
    if not m:
        return None
    mon = {"Jan": "01", "Feb": "02", "Mar": "03", "Apr": "04", "May": "05",
           "Jun": "06", "Jul": "07", "Aug": "08", "Sep": "09", "Oct": "10",
           "Nov": "11", "Dec": "12"}
    return f"{m.group(2)}-{mon[m.group(1)]}"


def load():
    posts = []
    with open(DATA, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                posts.append(json.loads(line))
    return posts


def main():
    posts = load()
    print("=" * 70)
    print("  第五人格 · 玩家社区舆情分析")
    print(f"  帖子数: {len(posts):,}")

    n_comments = 0
    comment_labels = Counter()
    topic_hits = Counter()
    monthly = defaultdict(lambda: {"n": 0, "pos": 0, "neg": 0, "comments": 0})
    top_posts = []
    neg_samples = []

    for p in posts:
        ptext = clean_text(p.get("text", ""))
        cc = int(p.get("comments_count", 0) or 0)
        rc = int(p.get("reposts_count", 0) or 0)
        ac = int(p.get("attitudes_count", 0) or 0)
        month = parse_month(p.get("created_at", ""))
        n_comments += len(p.get("comments", []))

        # 帖子情感 (基于正文)
        pp, pn, _ = score_text(ptext)

        # 评论情感 + 主题
        for c in p.get("comments", []):
            ct = clean_text(c.get("text", ""))
            if not ct:
                continue
            cp, cn, lab = score_text(ct)
            comment_labels[lab] += 1
            if month:
                monthly[month]["n"] += 1
                monthly[month]["comments"] += 1
                if lab == "positive":
                    monthly[month]["pos"] += 1
                elif lab == "negative":
                    monthly[month]["neg"] += 1
            # 主题词统计
            for topic, kws in TOPIC.items():
                if any(kw in ct.lower() for kw in kws):
                    topic_hits[topic] += 1
            if lab == "negative" and len(neg_samples) < 12:
                neg_samples.append(ct[:120])

        top_posts.append((ac + rc * 2 + cc * 3, ptext[:60], cc, rc, ac))

    # ---- 输出 ----
    tot_c = sum(comment_labels.values())
    print(f"  评论数: {n_comments:,}")
    print("-" * 70)
    print("  评论情感分布 (词典法, 粗粒度):")
    for lab in ("positive", "negative", "neutral"):
        c = comment_labels[lab]
        pct = c / tot_c * 100 if tot_c else 0
        print(f"    {lab:9s} {c:6,}  ({pct:4.1f}%)")

    print("-" * 70)
    print("  TOP 吐槽主题 (按评论命中数):")
    for topic, c in topic_hits.most_common(8):
        print(f"    {topic:14s} {c:,}")

    print("-" * 70)
    print("  月度情感走势 (评论量 / 负面占比):")
    for m in sorted(monthly):
        d = monthly[m]
        neg_pct = d["neg"] / d["n"] * 100 if d["n"] else 0
        bar = "#" * int(d["comments"] / max(1, max(x['comments'] for x in monthly.values())) * 30)
        print(f"    {m}: 评论 {d['comments']:5,}  负面 {neg_pct:4.1f}%  {bar}")

    print("-" * 70)
    print("  高互动 TOP 5 帖子 (点赞+转发*2+评论*3):")
    for score, txt, cc, rc, ac in sorted(top_posts, reverse=True)[:5]:
        print(f"    赞{ac:6,} 转{rc:6,} 评{cc:6,} | {txt}")

    print("-" * 70)
    print("  典型负面评论样例:")
    for s in neg_samples[:8]:
        print(f"    - {s}")

    print("=" * 70)
    print("  数据来源: HuggingFace 'JaydenChao101/IdentityV-weibo' (CC BY 4.0)")
    print("  说明: 词典法为 baseline, 细粒度分类建议接 LLM (见 llm_classify)。")

    # 可选: LLM 增强 (默认不执行, 需 OPENAI_API_KEY + openai 库)
    if os.environ.get("OPENAI_API_KEY"):
        try:
            llm_classify(posts)
        except Exception as e:
            print("  [LLM] 调用失败 (跳过):", e)


def llm_classify(posts):
    """细粒度分类: 把每条高赞评论送 LLM 打标 (情感+主题+诉求)。
    仅示例, 默认不运行。"""
    from openai import OpenAI
    client = OpenAI()
    samples = []
    for p in posts:
        for c in p.get("comments", [])[:3]:
            t = clean_text(c.get("text", ""))
            if t:
                samples.append(t)
    print(f"  [LLM] 将对 {len(samples)} 条评论做细粒度分类 (示例) ...")
    # 实际实现: 批量调用 client.chat.completions.create(...)


if __name__ == "__main__":
    main()

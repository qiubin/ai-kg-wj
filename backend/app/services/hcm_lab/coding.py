"""只读本地字典镜像。只在指定字典域精确匹配唯一编码，保留局部术语映射依据。"""

import json
from collections import defaultdict

# 映射的是基础概念。限定条件在原判断和人群字段中保留。
TERMS = {
    ("Disease", "法布雷病"): "法布里病",
    ("Complication", "临床房颤"): "心房颤动",
    ("Symptom", "不明原因晕厥"): "晕厥",
    ("ext.RiskFactor", "非持续性室速"): "非持续性室性心动过速",
}
RELATED = {
    "经胸超声心动图": ["经胸实时三维超声心动图检查", "二维超声心动图"],
    "心脏磁共振": ["心脏磁共振平扫", "心脏磁共振增强扫描"],
    "激发或负荷超声": ["负荷超声心动图"],
    "心脏淀粉样变": ["淀粉样变心脏损害"],
    "心脏性猝死": ["被描述为心脏性猝死"],
    "隐匿梗阻": ["梗阻性肥厚型心肌病", "肥厚型梗阻性心肌病"],
    "静息梗阻": ["梗阻性肥厚型心肌病", "肥厚型梗阻性心肌病"],
}
LEAF_TERMS = {
    "静息 LVOTG 峰值": ("ExamBasis", "左心室流出道压力阶差"),
    "激发后 LVOTG 峰值": ("ExamBasis", "左心室流出道压力阶差"),
    "静息或运动激发 LVOTG 最大值": ("ExamBasis", "左心室流出道压力阶差"),
    "合并临床房颤": ("Complication", "临床房颤"),
    "存在原因未明的晕厥": ("Symptom", "不明原因晕厥"),
}


def norm(x):
    return "".join(x.split()).casefold()


class Lexicon:
    def __init__(self, conn, names):
        self.domains = defaultdict(list)
        self.hits = defaultdict(dict)
        for cls, cat, dcode in conn.execute(
            "SELECT class_code,category,dict_code FROM dict_bindings WHERE enabled=1 ORDER BY class_code,category"
        ):
            self.domains[cls].append((cat, dcode or cat))
        for cls in ["ext.Subtype", "ext.Outcome", "ext.RiskFactor"]:
            self.domains[cls] = self.domains["Disease"]
        wanted = {
            norm(n)
            for n in names
            | set(TERMS.values())
            | {x for a in RELATED.values() for x in a}
            | {x[1] for x in LEAF_TERMS.values()}
        }
        aliases = defaultdict(list)
        for cat, code, syn in conn.execute(
            "SELECT category,target_code,synonym FROM dict_synonyms WHERE enabled=1 ORDER BY id"
        ):
            if norm(syn) in wanted:
                aliases[cat, code].append(syn)
        # 一次读取，按规范名、镜像同义词及已启用本地同义词构建仅含本批词条的小索引。
        for cat, code, term, syn in conn.execute(
            "SELECT category,code,term,synonyms_json FROM nlp_lexicon_terms WHERE trim(code)<>'' ORDER BY category,code,term"
        ):
            for candidate in [
                term,
                *json.loads(syn or "[]"),
                *aliases.get((cat, code), []),
            ]:
                value = norm(candidate)
                if value not in wanted:
                    continue
                group = self.hits[cat, value]
                method = "标准名" if candidate == term else "字典同义词"
                if code not in group or method == "标准名":
                    group[code] = dict(
                        term=term, code=code, category=cat, method=method
                    )

    def resolve(self, cls, name):
        lookup = TERMS.get((cls, name), name)

        def find(words):
            found = {}
            for cat, dcode in self.domains[cls]:
                for word in words:
                    for code, m in self.hits[cat, norm(word)].items():
                        found[dcode, code] = dict(**m, dictionary=dcode)
            return list(found.values())

        matches = find([lookup])
        if len(matches) == 1:
            match = matches[0]
            if name != lookup:
                match["method"] = "预研术语映射"
            return dict(status="已挂码", match=match, candidates=[])
        candidates = matches or find(RELATED.get(name, []))
        status = (
            "候选待核"
            if candidates
            else "未命中"
            if self.domains[cls]
            else "无绑定字典"
        )
        return dict(status=status, match=None, candidates=candidates)

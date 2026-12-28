"""业务链路组网与收入确认 Agent 的业务领域：剧集排播与收入确认。"""
from __future__ import annotations

import json
from copy import deepcopy
from typing import Any, Dict, Tuple

from app.agent import AgentError

AGENT_NAME = "deal-chain-agent"
BUSINESS_TASK = "剧集排播与收入确认：从播出资源对接、排播送审、平台上线到收入确认及回款的完整业务链路组网"
TARGET_USER = "影视公司业务运营负责人、财务收入确认负责人、法务与发行对接人"
DECISION_KEYS = ("nodes", "risks", "summary")
REVIEW_KEYS = ("approved", "adjustments", "review_note")

STAGES = ["播出资源对接", "排播送审", "平台上线", "收入确认", "回款"]
REQUIRED_DOCS = {
    "播出资源对接": ["播出意向书", "平台资源位确认单"],
    "排播送审": ["节目备案材料", "审片通过单"],
    "平台上线": ["上线排期确认函", "播控验收单"],
    "收入确认": ["发行合同", "结算单", "对账确认函"],
    "回款": ["发票", "收款回单"],
}

SAMPLE_TASK = {
    "project": "京西文化旅游-剧集排播与收入确认",
    "drama_title": "示例剧集A",
    "platform": "视频平台甲",
    "contract_amount_cny": 30000000,
    "revenue_rule": "按平台上线并取得结算单时点一次性确认",
    "installments": [{"stage": "上线", "ratio": 0.6}, {"stage": "结算完成", "ratio": 0.4}],
    "deadline": "2026-12-31",
    "constraints": ["需先完成审片", "结算单须双方盖章"],
}
VARIATION = {"contract_amount_cny": 18000000,
             "revenue_rule": "按上线天数分期确认，需逐月对账"}

SYSTEM_DECISION = """你是影视行业业务链路与收入确认评审专家。必须只输出 JSON 对象，字段：
- nodes: 非空数组，每项含 stage(须属于给定五阶段)、owner(责任方)、trigger(前置触发条件)、documents(非空字符串数组)、output(本节点可验收产物)、days(整数工期)
- risks: 非空数组，每项含 stage、risk、control(具体控制动作)
- summary: 一句话链路判断
节点必须按业务顺序覆盖全部给定阶段，不得用营销语代替具体单据与责任方。"""

SYSTEM_REVIEW = """你是财务收入确认与合规复核专家。必须只输出 JSON 对象，字段：
- approved: 布尔值
- adjustments: 数组，每项含 node_stage、field、new_value、reason；无调整时填 [{"node_stage":"无","field":"无","new_value":"无","reason":"链路与收入确认口径一致"}]
- review_note: 一句话复核结论
重点核对：收入确认时点是否与合同/结算单据匹配、每个节点的必需单据是否齐全、回款与发票是否闭环。"""


def validate_task(task: Dict[str, Any]):
    if not isinstance(task, dict):
        raise AgentError("BAD_TASK", "任务必须是 JSON 对象", "参照 examples/task.json 提交")
    for k in ("project", "drama_title", "platform", "contract_amount_cny", "revenue_rule", "installments"):
        if k not in task or task[k] in (None, "", [], {}):
            raise AgentError("MISSING_FIELD", f"缺少必填业务字段：{k}", "补齐 " + k + " 后重试")
    try:
        amt = float(task["contract_amount_cny"])
        if amt <= 0:
            raise ValueError
    except (TypeError, ValueError):
        raise AgentError("BAD_AMOUNT", "contract_amount_cny 必须为正数", "填写合同金额（人民币元）")
    if not isinstance(task["installments"], list) or not task["installments"]:
        raise AgentError("BAD_INSTALLMENTS", "installments 须为非空分期数组", "至少给出一期比例")


def decision_prompt(task: Dict[str, Any]) -> Tuple[str, str]:
    user = ("业务输入：\n" + json.dumps(task, ensure_ascii=False, indent=2)
            + "\n\n必须覆盖的阶段：" + json.dumps(STAGES, ensure_ascii=False)
            + "\n各阶段最低必需单据：" + json.dumps(REQUIRED_DOCS, ensure_ascii=False))
    return SYSTEM_DECISION, user


def execute_plan(task: Dict[str, Any], decision: Dict[str, Any], store) -> Dict[str, Any]:
    """工具 1：消费模型节点决策，补齐必需单据、计算分期金额与工期，生成链路对象。"""
    nodes = decision["nodes"]
    if not isinstance(nodes, list) or not nodes:
        raise AgentError("BAD_NODES", "模型决策 nodes 须为非空数组", "重新生成链路决策")
    by_stage = {}
    for n in nodes:
        if isinstance(n, dict) and n.get("stage") in STAGES:
            by_stage[n["stage"]] = deepcopy(n)
    ordered = []
    missing_docs = []
    for stage in STAGES:
        node = by_stage.get(stage, {"stage": stage, "owner": "待指派", "trigger": "前置节点完成",
                                    "documents": [], "output": "待确认产物", "days": 0})
        original_docs = list(node.get("documents") or [])
        docs = list(dict.fromkeys(original_docs + REQUIRED_DOCS[stage]))
        node["documents"] = docs
        node["days"] = max(0, int(node.get("days") or 0))
        ordered.append(node)
        for req in REQUIRED_DOCS[stage]:
            if req not in original_docs:
                missing_docs.append({"stage": stage, "document": req})
    amount = float(task["contract_amount_cny"])
    installments = []
    for it in task["installments"]:
        ratio = float(it.get("ratio", 0))
        installments.append({"stage": it.get("stage", "未命名"), "ratio": ratio,
                             "amount_cny": round(amount * ratio, 2)})
    total_ratio = round(sum(x["ratio"] for x in installments), 6)
    if abs(total_ratio - 1.0) > 1e-6:
        raise AgentError("BAD_RATIO", f"分期比例合计 {total_ratio} 不等于 1", "调整 installments 比例合计为 1")
    risks = [r for r in (decision.get("risks") or []) if isinstance(r, dict)]
    return {
        "chain": ordered,
        "installments": installments,
        "total_days": sum(n["days"] for n in ordered),
        "auto_added_documents": missing_docs,
        "risks": risks,
        "summary": decision.get("summary", ""),
        "revenue_rule": task["revenue_rule"],
    }


def review_prompt(task: Dict[str, Any], decision: Dict[str, Any], artifact: Dict[str, Any]) -> Tuple[str, str]:
    return SYSTEM_REVIEW, ("业务输入：" + json.dumps(task, ensure_ascii=False)
                           + "\n\n模型链路决策：" + json.dumps(decision, ensure_ascii=False)
                           + "\n\n工具生成的链路对象：" + json.dumps(artifact, ensure_ascii=False))


def apply_review(task: Dict[str, Any], decision: Dict[str, Any], artifact: Dict[str, Any],
                 review: Dict[str, Any], store) -> Dict[str, Any]:
    """工具 2：消费模型复核决定，修订链路并产出最终交付物与量化指标。"""
    chain = deepcopy(artifact["chain"])
    applied = []
    for adj in (review.get("adjustments") or []):
        if not isinstance(adj, dict) or adj.get("node_stage") == "无":
            continue
        for node in chain:
            if node["stage"] == adj.get("node_stage"):
                field = adj.get("field")
                if field in node:
                    node[field] = adj.get("new_value")
                    applied.append({"stage": node["stage"], "field": field, "reason": adj.get("reason", "")})
    doc_total = sum(len(n["documents"]) for n in chain)
    doc_covered = sum(1 for n in chain if all(d in n["documents"] for d in REQUIRED_DOCS[n["stage"]]))
    deliv = {
        "chain_scheme": chain,
        "installments": artifact["installments"],
        "risk_controls": artifact["risks"],
        "review_note": review.get("review_note", ""),
        "approved": bool(review.get("approved")),
        "adjustments_applied": applied,
    }
    metrics = {
        "node_count": len(chain),
        "stage_coverage": doc_covered,
        "required_document_count": sum(len(v) for v in REQUIRED_DOCS.values()),
        "document_count": doc_total,
        "risk_count": len(artifact["risks"]),
        "installment_count": len(artifact["installments"]),
        "total_contract_cny": float(task["contract_amount_cny"]),
        "planned_days": artifact["total_days"],
        "review_adjustments": len(applied),
    }
    return {"deliverables": deliv, "metrics": metrics, "review_note": review.get("review_note", "")}


def render_report(result: Dict[str, Any]) -> str:
    d = result["deliverables"]
    m = result["metrics"]
    lines = [
        "# " + result["agent"] + " · 交付报告",
        "",
        "**业务任务**：" + result["business_task"],
        "**目标用户**：" + result["target_user"],
        "**复核结论**：" + ("通过" if d["approved"] else "需人工复核") + " — " + d["review_note"],
        "",
        "## 链路组网方案",
        "",
        "| 阶段 | 责任方 | 前置触发 | 必需单据 | 可验收产物 | 工期(天) |",
        "|---|---|---|---|---|---|",
    ]
    for n in d["chain_scheme"]:
        lines.append("| " + " | ".join([
            str(n["stage"]), str(n.get("owner", "")), str(n.get("trigger", "")),
            "、".join(n.get("documents") or []), str(n.get("output", "")), str(n.get("days", 0))]) + " |")
    lines += ["", "## 收入确认与分期", "", "| 节点 | 比例 | 金额(元) |", "|---|---|---|"]
    for i in d["installments"]:
        lines.append(f"| {i['stage']} | {i['ratio']:.0%} | {i['amount_cny']:,.2f} |")
    lines += ["", "## 风险控制", ""]
    for r in d["risk_controls"]:
        lines.append(f"- **{r.get('stage','')}**：{r.get('risk','')} → {r.get('control','')}")
    lines += ["", "## 量化验收指标", "", "```json",
              json.dumps(m, ensure_ascii=False, indent=2), "```",
              "", "运行证据：`" + result["evidence"]["mode"] + "`，模型 `" + result["evidence"]["model"] + "`。"]
    return "\n".join(lines) + "\n"


def suggested_decision_for_test(task: Dict[str, Any]) -> Dict[str, Any]:
    """仅供离线单元测试工具函数使用；正式执行路径绝不调用本函数。"""
    return {
        "nodes": [{"stage": s, "owner": "业务运营", "trigger": "上一节点完成",
                   "documents": [REQUIRED_DOCS[s][0]], "output": s + "验收单", "days": 3} for s in STAGES],
        "risks": [{"stage": "收入确认", "risk": "结算单未盖章", "control": "双人复核盖章件后入账"}],
        "summary": "覆盖五阶段并关闭收入确认单据缺口",
    }

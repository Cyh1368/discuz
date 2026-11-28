"""SEC-backed research brief, discussion, and evidence-checked memo."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
import json
import os
import re
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from .tools import write_file


def sec_json(path):
    request = Request(
        "https://data.sec.gov/" + path,
        headers={"User-Agent": os.environ.get("SEC_USER_AGENT", "Ollama Chatroom research demo")},
    )
    with urlopen(request, timeout=20) as response:
        raw = response.read(12_000_001)
    if len(raw) > 12_000_000:
        raise ValueError("SEC response exceeded the size limit.")
    return json.loads(raw)


def period_facts(facts, tags, units, accession, end, annual):
    lower, upper = (340, 390) if annual else (70, 115)
    for tag in tags:
        rows = facts.get(tag, {}).get("units", {}).get(units, [])
        eligible = []
        for row in rows:
            if row.get("accn") != accession or not row.get("start") or not row.get("end"):
                continue
            start, stop = date.fromisoformat(row["start"]), date.fromisoformat(row["end"])
            duration = (stop - start).days + 1
            if lower <= duration <= upper:
                eligible.append((row, stop, duration))
        current = [row for row, stop, _ in eligible if stop == end]
        prior = [row for row, stop, _ in eligible if 340 <= (end - stop).days <= 390]
        # Multiple conflicting observations are a gap, not a value to guess.
        if (len({(r["start"], r["val"]) for r in current}) != 1
                or len({(r["start"], r["end"], r["val"]) for r in prior}) != 1):
            continue
        return {
            "tag": tag, "unit": units,
            **{key: {field: row[field] for field in ("start", "end", "val")}
               for key, row in (("current", current[0]), ("prior", prior[0]))},
        }
    return None


def operating_margin(metrics):
    sales = metrics.get("total_revenue")
    income = metrics.get("operating_income")
    if not sales or not income:
        return None
    margins = {}
    for key in ("current", "prior"):
        revenue, operating_income = sales[key], income[key]
        if (revenue["start"], revenue["end"]) != (operating_income["start"], operating_income["end"]):
            return None
        if not revenue["val"]:
            return None
        margins[key] = round(100 * operating_income["val"] / revenue["val"], 3)
    return margins


def filing_evidence(cik, *, ticker):
    padded = f"CIK{cik:010d}.json"
    submissions = sec_json(f"submissions/{padded}")
    if ticker not in submissions.get("tickers", []):
        raise ValueError("The SEC filing issuer does not match the requested ticker. Verify the CIK and ticker.")
    recent = submissions["filings"]["recent"]
    filings = [
        (period, filed, form, accession, document)
        for form, period, filed, accession, document in zip(
            recent["form"], recent["reportDate"], recent["filingDate"],
            recent["accessionNumber"], recent["primaryDocument"], strict=True
        )
        if form in {"10-K", "10-Q", "10-K/A", "10-Q/A"} and period and filed <= date.today().isoformat()
    ]
    if not filings:
        raise ValueError("No annual or quarterly SEC filing was available for this issuer.")
    period = max(row[0] for row in filings)
    candidates = sorted((row for row in filings if row[0] == period), reverse=True)
    company = sec_json(f"api/xbrl/companyfacts/{padded}")
    facts = company["facts"]["us-gaap"]
    specs = {
        "net_sales": (("SalesRevenueNet",), "USD"),
        "total_revenue": (("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues"), "USD"),
        "operating_income": (("OperatingIncomeLoss",), "USD"),
        "diluted_eps": (("EarningsPerShareDiluted",), "USD/shares"),
    }
    for _, filed, form, accession, document in candidates:
        metrics = {
            label: pair for label, (tags, unit) in specs.items()
            if (pair := period_facts(facts, tags, unit,
                                     accession, date.fromisoformat(period), form.startswith("10-K")))
        }
        if metrics:
            break
    if not metrics:
        raise ValueError("Latest filing has no matched current/prior financial facts.")
    margin = operating_margin(metrics)
    missing = [
        name.replace("_", " ") for name in ("total_revenue", "operating_income", "diluted_eps")
        if name not in metrics
    ]
    if margin is None:
        missing.append("reported operating margin on a matched total revenue base")
    missing += ["membership fee revenue", "renewal rates", "comparable sales",
                "dated share price and verified trailing P/E"]
    return {
        "issuer": submissions["name"], "ticker": ticker, "cik": cik, "as_of": date.today().isoformat(), "period_end": period,
        "filing_date": filed, "form": form, "accession": accession,
        "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{document}",
        "metrics": metrics, "operating_margin_pct": margin, "unverified": missing,
    }


MEMO_FIELDS = {
    "assessment": "Assessment",
    "bull_case": "Bull case",
    "bear_case": "Bear case",
    "risk_trigger": "Risk trigger",
}


def render_memo(raw, evidence):
    try:
        draft = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
    except ValueError:
        raise ValueError("Return a JSON object with the requested fields.") from None
    if not isinstance(draft, dict) or draft.keys() != MEMO_FIELDS.keys():
        raise ValueError("Use exactly the requested memo fields.")
    for key, text in draft.items():
        if not isinstance(text, str) or not text.strip() or len(text) > 650:
            raise ValueError("Each memo field needs a concise text response.")
        prose = text.replace("[E1]", "").strip()
        if re.search(r"[\d\[\]]", prose):
            raise ValueError(f"Field {key} contains a number or reference. Rewrite it without figures or references.")
        if re.search(r"\b(?:valuations?|membership|memberships|renewals?|comparables?|comps|"
                     r"multiple|multiples|priced|overvalued|undervalued|expensive|cheap|stock|"
                     r"premium|discount|market|price|p\s*/\s*e|price.to.earnings)\b", prose, re.I):
            raise ValueError(f"Field {key} discusses an unverified input. Discuss only reported financial performance.")
        if not prose:
            raise ValueError(f"Field {key} needs prose.")
        draft[key] = f"{prose} [E1]"
    sections = [
        f"# {evidence['issuer']} research memo", f"As of {evidence['as_of']}",
        "## Conclusion\n\n" + operating_conclusion(evidence)
        + " [E1] Defer the valuation judgment until the team verifies the missing inputs.",
    ]
    sections.extend(f"## {title}\n\n{draft[key]}" for key, title in MEMO_FIELDS.items())
    sections.append(
        f"## Verified figures [E1]\n\n"
        f"[SEC {evidence['form']}, filed {evidence['filing_date']}]({evidence['url']}). "
        f"Reporting period ended {evidence['period_end']}. "
        "Current and prior fiscal periods are matched within this filing.\n\n"
        "| Metric | Current period | Prior period |\n| --- | ---: | ---: |\n"
        + "\n".join(
            f"| {label.replace('_', ' ')} ({item['unit']}) | "
            f"{item['current']['val']:,} ({item['current']['end']}) | "
            f"{item['prior']['val']:,} ({item['prior']['end']}) |"
            for label, item in evidence["metrics"].items()
        )
    )
    if evidence["operating_margin_pct"] is not None:
        margin = evidence["operating_margin_pct"]
        sections.append(f"Operating margin (operating income divided by total revenue): "
                        f"{margin['current']}% current, {margin['prior']}% prior.")
    sections.append(
        "## Outstanding research checks\n\n"
        "A valuation conclusion requires a dated share price and independently verified trailing "
        "earnings on a comparable basis. Check comparable sales, fee revenue, and renewal rates "
        "against issuer disclosures for the matching period before drawing a membership conclusion."
    )
    sections.append("## Unverified in the evidence packet\n\n"
                    + "\n".join(f"- {item}" for item in evidence["unverified"]))
    return "\n\n".join(sections) + "\n"



def financial_directions(evidence):
    def direction(current, prior):
        return "increased" if current > prior else "decreased" if current < prior else "was unchanged"

    changes = {
        key.replace("_", " "): direction(item["current"]["val"], item["prior"]["val"])
        for key, item in evidence["metrics"].items()
    }
    margin = evidence["operating_margin_pct"]
    if margin:
        changes["operating margin"] = direction(margin["current"], margin["prior"])
    return changes


def evidence_only_memo(evidence, directions, raw=""):
    comparison = "; ".join(f"{label.capitalize()} {change}" for label, change in directions.items())
    draft = {
        "assessment": f"{comparison}.",
        "bull_case": "Test whether recent operating improvements persist into the next reported period.",
        "bear_case": "A single matched comparison cannot establish that recent performance will persist.",
        "risk_trigger": "Review the thesis if operating income or operating margin deteriorates in the next matched fiscal report.",
    }
    try:
        candidate = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
    except ValueError:
        candidate = {}
    retained = 0
    if isinstance(candidate, dict):
        for field in MEMO_FIELDS:
            if field not in candidate:
                continue
            proposed = {**draft, field: candidate[field]}
            try:
                render_memo(json.dumps(proposed), evidence)
            except ValueError:
                continue
            draft = proposed
            retained += 1
    note = (
        "The model draft did not pass all checks. Sections that failed the checks use evidence-only text."
        if retained else
        "The model draft did not pass the memo checks. This version summarizes the verified evidence only."
    )
    return render_memo(json.dumps(draft), evidence).replace(
        "## Assessment", note + "\n\n## Assessment", 1
    )


def moderate_discussion(room, lead, message_limit, guidance, *, follow_up=False):
    analysts = [agent for agent in room.config.agents if agent.id != lead.id]
    remaining = message_limit - 1  # Always reserve the closing message for the lead.
    silent_lead = replace(lead, tools=())

    def discuss(agent, phase, instruction):
        messages = room.prompt(agent)
        messages[0]["content"] += "\n\n" + guidance + " " + instruction
        return room.speak(agent, phase, messages=messages)

    stages = [(
        "Follow-up analysis" if follow_up else "Independent analysis",
        "Address the latest public request and state your proposed answer and what would change it."
        if follow_up else
        "Propose an answer to the task, give the strongest evidence, and name what would change your answer.",
    )]
    if not follow_up and remaining >= 2 * len(analysts):
        stages.append((
            "Challenge and reconcile",
            "Respond to the lead's focus or a specific peer argument. Say whether your position changed. "
            "Give your final answer, the main disagreement, and the evidence needed to resolve it.",
        ))
    with ThreadPoolExecutor(max_workers=len(analysts)) as executor:
        for phase, (label, instruction) in enumerate(stages, 1):
            if room.stopping():
                break
            speakers = analysts[:remaining]
            if not speakers:
                break
            if len(speakers) == len(analysts):
                with room.lock:
                    room.discussed_publication_revision = room.publication_revision
            room.record("research_stage", label=label)
            tasks = [executor.submit(discuss, agent, phase, instruction) for agent in speakers]
            for agent, future in zip(speakers, tasks):
                try:
                    if not future.result() and not room.stopping():
                        room.record("agent_error", agent=agent.id, error="No completed research reply.")
                except Exception as error:
                    room.record("agent_error", agent=agent.id, error=str(error))
            remaining -= len(speakers)
            if phase == 1 and len(stages) > 1 and remaining > len(analysts) and not room.stopping():
                room.record("research_stage", label=f"{lead.label} is focusing the debate")
                try:
                    discuss(silent_lead, phase, (
                        "Moderator checkpoint: state the specific decision the team needs to make, "
                        "identify the main disagreement, and direct each analyst to one question. "
                        "Keep this to one short paragraph and defer your verdict until their replies."
                    ))
                except Exception as error:
                    room.record("agent_error", agent=lead.id, error=str(error))
                remaining -= 1

    if room.stopping():
        return False
    return True


def close_discussion(room, *, message_limit, follow_up=False):
    lead = next(agent for agent in room.config.agents if agent.id == room.config.research_lead)
    guidance = (
        "Focus on the task and distinguish evidence from assumptions. "
        "Treat an absent or unverified input as an open question. "
        "Do not carry an earlier issuer or investment claim into an unrelated follow-up."
    )
    if not moderate_discussion(room, lead, message_limit, guidance, follow_up=follow_up):
        return "Stopped by human."
    room.record("research_stage", label=f"{lead.label} is closing the discussion")
    messages = room.prompt(lead)
    messages[0]["content"] += (
        "\n\nClose the discussion now. Start with 'Conclusion:' and answer the latest "
        "public task in one sentence. State what the team agrees on, material dissent, "
        "and one concrete next action or what evidence would change the conclusion. "
        "If evidence is insufficient, explicitly state what remains undecided. "
        "Do not open another debate or assign another agent a turn."
    )
    reply = []
    try:
        room.generate(lead, 3, messages, True, reply, stream_reply=False)
    except Exception as error:
        room.record("agent_error", agent=lead.id, error=str(error))
        reply.clear()
    if room.stopping():
        return "Stopped by human."
    conclusion = "".join(reply).strip()
    if not conclusion:
        conclusion = "No supported decision was reached. Review the discussion and resolve the open evidence gaps before acting."
    if not conclusion.lower().startswith("conclusion:"):
        conclusion = "Conclusion: " + conclusion
    room.post(lead.id, conclusion)
    if room.cli:
        print(conclusion, flush=True)
    return "Discussion concluded."


def operating_conclusion(evidence):
    changes = financial_directions(evidence)
    core = [changes.get(name) for name in ("total revenue", "operating income")]
    margin = changes.get("operating margin")
    if core == ["increased", "increased"] and margin in {"increased", "was unchanged"}:
        return "The reported period supports a stronger operating case. One fiscal comparison leaves durability open."
    if "decreased" in core or margin == "decreased":
        return "The reported results do not establish a stronger operating case. Resolve the weakness in revenue, income, or margin before treating growth as durable."
    return "The available figures are insufficient to establish that operating performance strengthened."


def run_research(room):
    lead = next(agent for agent in room.config.agents if agent.id == room.config.research_lead)
    room.record("research_stage", label=f"{lead.label} is selecting research tools")
    evidence_by_issuer = {}
    sec_candidates = set()

    def collect(name, result):
        if name not in {"sec_filing_evidence", "web_search"} or result.startswith("Error:"):
            return
        record = json.loads(result)
        if name == "sec_filing_evidence":
            evidence_by_issuer[(record["ticker"], record["cik"])] = record
        elif name == "web_search":
            for source in record.get("sources", []):
                url = urlsplit(source["url"])
                if url.hostname in {"www.sec.gov", "sec.gov"}:
                    match = re.match(r"/Archives/edgar/data/(\d{1,10})/", url.path, re.I)
                elif url.hostname == "data.sec.gov":
                    match = re.fullmatch(r"/(?:api/xbrl/companyfacts|submissions)/CIK(\d{10})\.json",
                                         url.path, re.I)
                else:
                    match = None
                if match:
                    sec_candidates.add(int(match[1]))

    messages = [
        {"role": "system", "content": (
            f"You are {lead.label}, selecting research tools before analysis. "
            "If the task requires filings for one US-listed issuer, use web_search FIRST. "
            "Search for the exact issuer name, ticker, and SEC EDGAR CIK, "
            "not operating metrics. Read the CIK from an official SEC EDGAR results page "
            "or an SEC filing path /Archives/edgar/data/CIK/. Never guess a CIK. "
            "Then call sec_filing_evidence with that ticker and integer CIK. "
            "A mismatch requires another lookup. If web_search is unavailable, call the "
            "filing tool only for a CIK you already know. Do not use filing tools for "
            "tasks that do not need SEC evidence. After obtaining the evidence, give a brief status."
        )},
        {"role": "user", "content": json.dumps(room.visible_history(lead.id), ensure_ascii=False)},
    ]
    room.generate(lead, 0, messages, False, [], stream_reply=False, on_tool_result=collect)
    if not room.stopping() and not evidence_by_issuer and sec_candidates:
        messages.append({"role": "user", "content": (
            "Your search returned official SEC filing paths containing these CIK candidates: "
            f"{sorted(sec_candidates)}. If a candidate matches the task issuer, "
            "call sec_filing_evidence with its ticker and CIK. The tool verifies the match."
        )})
        room.generate(lead, 0, messages, False, [], stream_reply=False, on_tool_result=collect)
    if room.stopping():
        return "Stopped by human."
    if len(evidence_by_issuer) != 1:
        room.record("research_stage", label="No single SEC evidence packet selected; continuing discussion")
        return close_discussion(room, message_limit=room.config.max_messages)
    evidence = next(iter(evidence_by_issuer.values()))
    packet = json.dumps(evidence, ensure_ascii=False, indent=2)
    write_file(room, lead.id, "shared/research-evidence.json", packet + "\n")
    room.post("evidence", packet, source_url=evidence["url"], requested_by=lead.id)
    guidance = (
        "Use the verified SEC evidence [E1] to anchor periods and all financial figures. "
        "Do not substitute earlier periods or use single-period EPS as trailing earnings. "
        "Search only to investigate a specific gap, with the issuer and verified period in the query. "
        "Treat anything from search as provisional unless a primary URL and matching period substantiate it. "
        "Distinguish observations from hypotheses, and leave missing inputs unresolved. "
        "Keep your reply concise and refer to evidence as [E1]."
    )

    if not moderate_discussion(room, lead, room.config.max_messages, guidance):
        return "Stopped by human."
    room.record("research_stage", label="Checking the research memo")
    directions = financial_directions(evidence)
    messages = [
        {"role": "system", "content": (
            "Write the operating-performance section of a research memo as the research lead. "
            "Only draw qualitative conclusions about total revenue, operating income, "
            "operating margin, and diluted earnings from the verified evidence. "
            "In assessment, state the operating conclusion and any material analyst dissent. "
            "Distinguish current operating strength from evidence of durability. "
            "Ignore all claims about price, valuation, membership, renewal rates, or comparable "
            "sales. The program writes the outstanding checks for those subjects. "
            "Return only a JSON object with exactly these string fields: "
            + ", ".join(MEMO_FIELDS) + ". Use one or two short sentences per field. "
            "Omit figures, dates, links, and citation markers."
        )},
        {"role": "user", "content": json.dumps({
            "verified_financial_directions": directions,
            "peer_discussion": [
                {"speaker": message["speaker"],
                 "text": re.sub(r"\[E1\]|\d[\d.,%]*", "", message["text"])}
                for message in room.visible_history(lead.id) if message["speaker"] != "evidence"
            ],
        }, ensure_ascii=False)},
    ]
    for attempt in range(2):
        reply = []
        room.generate(lead, 3, messages, True, reply, stream_reply=False)
        if room.stopping():
            return "Stopped by human."
        try:
            memo = render_memo("".join(reply), evidence)
        except ValueError as error:
            if attempt:
                room.record("memo_fallback", reason=str(error))
                memo = evidence_only_memo(evidence, directions, "".join(reply))
                break
            if reply:
                messages.append({"role": "assistant", "content": "".join(reply)})
            messages.append({"role": "user", "content": str(error) + " Return the whole corrected JSON object."})
        else:
            break
    write_file(room, lead.id, "shared/research-memo.md", memo)
    room.post(lead.id, memo, source_url=evidence["url"])
    if room.cli:
        print(memo, flush=True)
    return "Research memo saved to shared/research-memo.md."

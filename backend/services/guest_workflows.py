"""Bounded guest-facing actions. All writes run in the conversation transaction."""
import re

from sqlalchemy import select

from ..agents.grounding import active_work
from ..models import TroubleshootingSession, utc_now
from ..operations_schemas import ExecutionResult
from ..playbook_schemas import ActionType, Evidence, IssueClassification, Trigger
from .action_executor import execute_message, execute_plan, guest_confirmations, record_guest_confirmation
from .audit_service import record
from .issue_classifier import BREATHING_EMERGENCY, CEILING_HAZARD, GAS_HAZARD, classify_issues
from .issue_proposals import stay_discrepancy
from .operational_priority import guest_facts


CHECKOUT = re.compile(r"\b(?:check[ -]?out|leave the apartment)\b", re.I)
CHECKIN = re.compile(r"\b(?:check[ -]?in|arrival)\b", re.I)
WIFI = re.compile(r"\b(?:wi[ -]?fi|internet|network)\b", re.I)
WIFI_INFO = re.compile(r"\b(?:password|network name|credentials|which network|wi[ -]?fi details)\b", re.I)
STATUS = re.compile(r"\b(?:any update|status of|my requests|already reported|nobody has helped|nobody has come)\b", re.I)
RELOCATE = re.compile(r"\b(?:relocat(?:e|ion)|move (?:us|to|today|somewhere else|rooms?)|hotel for tonight|another (?:suitable )?(?:apartment|room|place)|change apartments?|can(?:not|'t) stay here without)\b", re.I)
WITHDRAWAL = re.compile(r"\b(?:no longer (?:need|want) to move|(?:cancel|withdraw) (?:the |my |our )?(?:move|relocation)(?: request)?|(?:do not|don't) (?:need|want) to move|booked our own hotel)\b", re.I)
WIFI_RECOVERY = re.compile(
    r"\b(?:(?:wi[ -]?fi|internet|wlan) (?:is )?(?:working|works|back|funktioniert)(?: (?:perfectly|fine|again|now|wieder))*|"
    r"(?:both|all) devices (?:are |work )?(?:back )?online|everything is (?:back to normal|fixed)|"
    r"i fixed it myself|there is no (?:wi[ -]?fi )?problem anymore)\b", re.I)
WIFI_UNRESOLVED = re.compile(
    r"\b(?:not (?:on |my |the )*(?:phone|laptop|tablet|working|connect)|stopped (?:working|again)|"
    r"nothing (?:has )?changed|still (?:broken|down|offline|not)|only worked|worked briefly|"
    r"never worked|(?:can't|cannot|won't) connect|geht (?:immer noch )?nicht)\b", re.I)
WIFI_CANCEL = re.compile(r"\b(?:no technician (?:is )?needed|(?:don't|do not) need a technician|(?:cancel|close|withdraw) (?:my |the )?(?:wi[ -]?fi|internet) (?:request|ticket))\b", re.I)
WIFI_UNCERTAIN = re.compile(r"\?|\b(?:if|maybe|not sure|i think|might|hopefully|temporarily|for now|only briefly|used to|yesterday|earlier|last night)\b", re.I)
QUESTION = re.compile(r"\?|\b(?:what|when|where|how|tell me|can i|is there|do you)\b", re.I)
SUPPLIES = re.compile(r"\b(?:(?P<count>\d{1,2}|one|two|three|four|five|six)\s+)?(?:extra\s+)?(?P<item>towels?|toilet(?: paper|ries)|soap|shampoo)\b", re.I)
KITCHEN = re.compile(r"\b(?:(?P<count>\d{1,2}|one|two|three|four|five|six)\s+)?(?:extra\s+)?(?P<item>kettles?|frying pans?|cutlery|utensils?|saucepans?|pots?)\b", re.I)
SERVICE = re.compile(r"\b(?:arrange|bring|deliver|provide|send|extra|could we have|may i have)\b", re.I)
TIMING = re.compile(r"\b(?:today|tomorrow|tonight|this (?:morning|afternoon|evening)|by (?:[01]?\d|2[0-3]):[0-5]\d)\b", re.I)
MULTI = re.compile(r"\b(?:all devices|both devices|multiple devices|every device|none of (?:the |our )?devices|(?:phone and (?:my |the )?laptop|laptop and (?:my |the )?phone) (?:can.?t|cannot|won.?t|are unable))\b", re.I)
SINGLE = re.compile(r"\b(?:only (?:my |the )?(?:phone|laptop|tablet)|(?:laptop|tablet|second device|other device) (?:is |still )?(?:connected|works|working))\b", re.I)
ATTEMPT = re.compile(r"\b(?:already tried|after reconnecting|tried again|reconnected|reconnecting|still (?:cannot|can't|not|won't|doesn't))\b", re.I)
VAGUE_FIXED = re.compile(r"\s*(?:it (?:works|is working) now|it(?:'s| is) fixed)[.!]?(?:\s+(?:thanks|thank you)[.!]?)?\s*", re.I)
SOCIAL = re.compile(r"\s*(?:(?:hi|hello|hey|thanks|thank you|good morning|good evening)[!. ,]*)+\s*", re.I)
REPORT_ON_SITE = re.compile(r"\b(?:when i arrived|i (?:just )?arrived|we (?:just )?arrived|we are inside|i am inside)\b", re.I)


def emergency_guidance(reservation, classifications, message=""):
    if not any(item.issue_type in {"physical_danger", "smoke_alarm"} for item in classifications):
        return None
    number = "112" if reservation.unit.country.upper() in {"DE", "AT", "GERMANY", "AUSTRIA"} else "local emergency services"
    if BREATHING_EMERGENCY.search(message):
        if re.search(r"\b(?:atemnot|keine luft)\b", message, re.I) and number == "112":
            return "Rufen Sie bei starker Atemnot sofort 112 an. Verlassen Sie den betroffenen Bereich, wenn das sicher möglich ist."
        return f"Call {number} now for severe trouble breathing. Move away from the affected area if safe. Do not wait for our support team."
    if GAS_HAZARD.search(message):
        if re.search(r"\b(?:outside|outdoors|draußen)\b", message, re.I):
            return (f"Stay outside and move away from the affected entrance. Do not go back inside. "
                    f"Call {number} from a safe location now. Do not wait for our support team.")
        if re.search(r"\b(?:gasgeruch|riecht nach gas)\b", message, re.I) and number == "112":
            return "Verlassen Sie das Gebäude, wenn das sicher möglich ist. Benutzen Sie drinnen keine Schalter, Flammen oder Telefone. Rufen Sie von draußen 112 an."
        return (f"Leave the building if you can do so safely. Do not use electrical switches, flames, or your phone inside. "
                f"Call {number} from outside. Do not wait for our support team.")
    if CEILING_HAZARD.search(message):
        return (f"Move away from the affected room. Do not touch wet electrical fixtures or switches. "
                f"If anyone is in danger or the ceiling may collapse, call {number} from a safe location. Do not wait for our support team.")
    electrical = " Do not touch the socket or try to repair it." if re.search(r"\b(?:socket|outlet|electrical|wiring)\b", message, re.I) else ""
    return (f"Leave the area or apartment if you can do so safely.{electrical} "
            f"If there is smoke, fire, or immediate danger, call {number} from a safe location now. "
            "Do not wait for our support team.")


def information(message, context, findings, tickets):
    if not QUESTION.search(message) and not STATUS.search(message):
        return []
    answers = []
    if CHECKOUT.search(message):
        date = context.check_out.strftime("%d %B %Y")
        if context.provenance == "arbio_mock":
            answers.append(("checkout", f"Your checkout date is {date}. The reservation summary says 11:00, while the guide shows 10:00. I’ve recorded this for Guest Communication to verify before you plan your departure.", False))
        else:
            time = context.check_out_time
            answers.append(("checkout", f"Your checkout date is {date}." + (f" Checkout time is {time:%H:%M} local time." if time else " I don’t have a verified checkout time for this booking."), bool(time)))
    if CHECKIN.search(message) and not re.search(r"\b(?:password|code|unlock|keybox)\b", message, re.I):
        date = context.check_in.strftime("%d %B %Y")
        details = f" Check-in starts at {context.check_in_time:%H:%M} local time." if context.check_in_time else ""
        answers.append(("checkin", f"Your check-in date is {date}.{details} You can find arrival instructions in your reservation page.", True))
    if (WIFI.search(message) and WIFI_INFO.search(message)) or any(
        item.issue_type == "wifi_credentials" and item.intent == "question" for item in findings
    ):
        answers.append(("wifi_credentials", "I can’t verify a Wi-Fi password for this stay in chat. Check the Wi-Fi section of your reservation or check-in guide. If it’s missing, message support through your booking platform so they can verify the network for your apartment.", False))
    if re.search(r"\bparking\b", message, re.I):
        text = ("Parking depends on availability and confirmation. Please check with support before relying on a space."
                if context.provenance == "arbio_mock" else "I don’t have verified parking instructions for this stay. Please check your reservation guide or ask support to confirm.")
        answers.append(("parking", text, context.provenance == "arbio_mock"))
    if re.search(r"\b(?:amenities|property information|apartment name|which apartment)\b", message, re.I):
        amenities = f" I can confirm these amenities: {', '.join(context.amenities)}." if context.amenities else ""
        answers.append(("property", f"Your reservation is for {context.unit_name}.{amenities}", True))
    if re.search(r"\b(?:how (?:do i|to|can i) use|appliance instructions)\b", message, re.I):
        answers.append(("appliance", "I don’t have verified instructions for that appliance. Check the apartment guide, or tell support the appliance and model so they can confirm the right instructions.", False))
    if re.search(r"\b(?:available services|what services|services are available)\b", message, re.I):
        answers.append(("services", "You can request towels, toiletries or expected kitchen items here. Our local team can check stock and let you know what’s available.", True))
    if STATUS.search(message) and not any(item.issue_type != "unknown" for item in classify_issues(message)):
        summary = "; ".join(f"{ticket.title} ({ticket.reference}) is {ticket.status.replace('_', ' ')}" for ticket in tickets)
        answers.append(("request_status", summary + "." if summary else "There are no active requests for this stay.", True))
    return answers


def wifi_workflow(session, engine, reservation, message, context, contexts, workflow, reports, confirmed):
    issue = "poor_wifi"
    body = message.body
    active = [item for item in active_work(session, reservation.id) if item.issue_type == issue]
    scope = "single" if SINGLE.search(body) or (WIFI_RECOVERY.search(body) and WIFI_UNRESOLVED.search(body)
                              and not MULTI.search(body)) else "multiple" if MULTI.search(body) else (
        workflow.device_scope if workflow else "unknown")
    rule = engine.get_rule(issue)
    if workflow is None:
        workflow = TroubleshootingSession(conversation_id=message.conversation_id, issue_type=issue,
                                          stage="assessing", device_scope=scope)
        session.add(workflow)
    workflow.device_scope = scope
    if confirmed:
        first_confirmation = workflow.stage != "verified_by_guest"
        workflow.stage = "verified_by_guest"
        if first_confirmation:
            record(session, "troubleshooting_resolved", "Guest confirmed their connection is working.",
                   conversation_id=message.conversation_id, message_id=message.id, issue_type=issue)
        if active:
            return record_guest_confirmation(session, engine, reservation, message, issue)
        return ExecutionResult(issue_type=issue, rule_id=rule.id, outcome="troubleshooting_resolved"), (
            "Glad your Wi-Fi is working again. I’ve recorded that the connection is working for you.")
    if reports and (active or (scope == "multiple" and workflow.stage == "guidance_sent" and ATTEMPT.search(body))):
        workflow.stage = "escalated"
        plan = engine.build_action_plan(issue, context, {Trigger.PERSISTS} if not active else ())
        if plan.ticket_required and plan.action not in {ActionType.CLARIFY, ActionType.REVIEW}:
            result, reply = execute_plan(session, engine, reservation, message, plan, contexts)
            if result.ticket:
                # Maintenance can review the issue while Guest Communication keeps the conversation.
                result.human_review_required = False
                return result, f"The connection still needs investigation. Request {result.ticket.reference} is with our maintenance team for review."
            return result, reply
    workflow.stage = "guidance_sent"
    record(session, "troubleshooting_guidance", "Provided approved reconnection steps.",
           conversation_id=message.conversation_id, message_id=message.id, device_scope=scope, issue_type=issue)
    prompt = (
        "Since another device is connected, let’s focus on the affected device. Disconnect from the Wi‑Fi and reconnect on that device. Does it connect now?"
        if scope == "single" else
        "Disconnect from the apartment Wi‑Fi and reconnect on your device. If you can, try a second device too. Which devices can connect after that?"
    )
    return ExecutionResult(issue_type=issue, rule_id=rule.id, outcome="troubleshooting_guided"), prompt


def execute_emergency(session, engine, reservation, message, context, contexts, classifications):
    guidance = emergency_guidance(reservation, classifications, message.body)
    if not guidance:
        return None
    primary = next((item for item in classifications if item.issue_type == "physical_danger"), None)
    primary = primary or next(item for item in classifications if item.issue_type == "smoke_alarm")
    outcomes, _ = execute_message(session, engine, reservation, message, context, contexts,
                                  identified=[primary], confirmed=[])
    ticket = next((item.ticket for item in outcomes if item.ticket), None)
    if ticket:
        if any(item.outcome == "ticket_created" for item in outcomes):
            record(session, "emergency_escalated", "Recorded emergency work in the internal duty queue.",
                   reservation_id=reservation.id, conversation_id=message.conversation_id,
                   message_id=message.id, ticket_id=ticket.id, team="property_management",
                   duty_action="Guest Communication to alert on-call Property Management")
        guidance += " I’ve flagged your report in our urgent support queue."
    return outcomes, [guidance]


def execute_guest_turn(session, engine, reservation, message, context, contexts, decision):
    body = message.body
    baseline = [item for item in classify_issues(body) if item.issue_type != "unknown"]
    reports = {item.issue_type: item for item in (
        baseline if decision.identified is None else decision.identified) if item.issue_type != "unknown"}
    safety_issues = [item for item in [*baseline, *reports.values()]
                     if item.issue_type in {"physical_danger", "smoke_alarm"}]
    emergency = execute_emergency(session, engine, reservation, message, context, contexts, safety_issues)
    if emergency:
        return emergency
    if decision.report.status == "untrusted_instruction":
        return execute_message(session, engine, reservation, message, context, contexts,
                               identified=decision.identified, confirmed=decision.confirmed)
    for item in baseline:
        if item.issue_type in {"poor_wifi", "no_hot_water", "dirty_bathroom"}:
            reports.setdefault(item.issue_type, item)
    explicit_confirmation = set(guest_confirmations(body))
    confirmed = explicit_confirmation | set(decision.confirmed or [])
    if "poor_wifi" in explicit_confirmation and not any(item.issue_type == "poor_wifi" for item in baseline):
        # A description of steps already taken is not an ongoing Wi-Fi complaint.
        reports.pop("poor_wifi", None)
    results, replies = [], []
    audit = {"conversation_id": message.conversation_id, "message_id": message.id}
    if decision.report.mode == "deterministic":
        record(session, "gemini_fallback", "Used the deterministic guest workflow.",
               reason=decision.report.status, **audit)
    discrepancy = stay_discrepancy(context, message.created_at)
    if discrepancy and (
        REPORT_ON_SITE.search(body) or "unable_to_enter" in reports
    ):
        record(session, "reservation_discrepancy", "Guest report may refer to a different stay or time.",
               reservation_id=reservation.id, **audit)
        replies.append(f"I found the selected booking for {context.check_in:%d %B %Y} to {context.check_out:%d %B %Y}. "
                       + discrepancy)
    for key, text, verified in information(body, context, decision.report.findings, active_work(session, reservation.id)):
        replies.append(text)
        record(session, "information_answered" if verified else "information_unavailable",
               "Used reservation context to answer an information request.", intent=key, **audit)
        results.append(ExecutionResult(issue_type="wifi_credentials" if key == "wifi_credentials" else "unknown",
                                       rule_id="rule-01" if key == "wifi_credentials" else "rule-16",
                                       outcome="information_provided" if verified else "information_unavailable"))
    if results:
        reports.pop("wifi_credentials", None)
    if WITHDRAWAL.search(body) and not re.search(r"\brefund\b", body, re.I):
        reports.pop("payment_dispute", None)
    supply = SUPPLIES.search(body) if SERVICE.search(body) else None
    kitchen = KITCHEN.search(body) if SERVICE.search(body) and supply is None else None
    supply = supply or kitchen
    if supply:
        fulfillment_issue = "missing_kitchen_equipment" if kitchen else "missing_supplies"
        reports.pop(fulfillment_issue, None)
        count = supply["count"]
        quantity = int(count) if count and count.isdecimal() else (
            ["one", "two", "three", "four", "five", "six"].index(count.lower()) + 1 if count else None)
        timing = TIMING.search(body)
        if context.status in {"cancelled", "canceled", "no_show", "completed"} or message.created_at.date() > context.check_out:
            replies.append("Please confirm the active reservation before we arrange supplies.")
        elif quantity == 0:
            replies.append("How many items would you like us to arrange?")
        else:
            rule = engine.get_rule(fulfillment_issue)
            plan = engine.build_action_plan(rule.issue_type, context)
            result, fallback = execute_plan(session, engine, reservation, message, plan, contexts)
            results.append(result)
            if result.ticket:
                record(session, "service_fulfillment_requested", "Assigned an internal stock and fulfillment check.",
                       item=supply["item"].lower(), quantity=quantity, requested_timing=timing[0].lower() if timing else None,
                       ticket_reference=result.ticket.reference, ticket_id=result.ticket.id, **audit)
                label = f"{quantity} {supply['item'].lower()}" if quantity else supply["item"].lower()
                replies.append(f"I’ve recorded your request for {label} under {result.ticket.reference}. Housekeeping can check stock and arrange the next step.")
            else:
                replies.append(fallback)
    workflow = session.get(TroubleshootingSession, (message.conversation_id, "poor_wifi"))
    active = active_work(session, reservation.id)
    active_issues = {item.issue_type for item in active if item.issue_type}
    wifi_context = WIFI.search(body) or ((workflow or "poor_wifi" in active_issues) and not (
        (active_issues | set(reports)) - {"poor_wifi", "payment_dispute"}))
    if wifi_context:
        confirmed.discard("poor_wifi")
        unresolved = WIFI_UNRESOLVED.search(body) or any(
            item.issue_type == "poor_wifi" for item in baseline)
        if not unresolved and not WIFI_UNCERTAIN.search(body) and (
            WIFI_RECOVERY.search(body) or "poor_wifi" in explicit_confirmation
        ):
            confirmed.add("poor_wifi")
            reports.pop("poor_wifi", None)
        elif unresolved and "poor_wifi" not in reports:
            reports["poor_wifi"] = IssueClassification(issue_type="poor_wifi", matched_signals=["wifi_followup"])
        if WIFI_CANCEL.search(body) and "poor_wifi" not in confirmed and not unresolved:
            reports.pop("poor_wifi", None)
            if not re.search(r"\b(?:refund|booking|reservation|payment)\b", body, re.I):
                reports.pop("payment_dispute", None)
            replies.append("Are you asking us to stop the technician request, or is the connection also working again? I haven’t marked it fixed.")
        if WIFI.search(body) and WIFI_UNCERTAIN.search(body) and not unresolved and not WIFI_INFO.search(body):
            reports.pop("poor_wifi", None)
            if not replies:
                replies.append("Is the connection stable now, and are all affected devices able to connect?")
        if "poor_wifi" in confirmed and WIFI_CANCEL.search(body) and not re.search(
            r"\b(?:refund|booking|reservation|payment)\b", body, re.I
        ):
            reports.pop("payment_dispute", None)
    unambiguous_wifi = workflow and workflow.stage == "guidance_sent" and not active and not reports and VAGUE_FIXED.fullmatch(body)
    wifi_followup = "poor_wifi" not in confirmed and workflow and workflow.stage == "guidance_sent" and ATTEMPT.search(body) and (
        WIFI.search(body) or (not reports and not (active_issues - {"poor_wifi"}) and not confirmed))
    wifi_report = "poor_wifi" in reports or bool(wifi_followup)
    if wifi_report or "poor_wifi" in confirmed or unambiguous_wifi:
        reports.pop("poor_wifi", None)
        fixed = ("poor_wifi" in confirmed or unambiguous_wifi) and not wifi_report
        confirmed.discard("poor_wifi")
        result, reply = wifi_workflow(session, engine, reservation, message, context, contexts, workflow, wifi_report, fixed)
        results.append(result)
        replies.append(reply)
    competing_wifi = workflow and workflow.stage == "guidance_sent"
    if (not results and not reports and not confirmed and not competing_wifi
        and VAGUE_FIXED.fullmatch(body) and len(active) == 1):
        issue_type = active[0].issue_type
        if issue_type and any(condition.evidence == Evidence.GUEST
                              for condition in engine.get_rule(issue_type).resolution_conditions):
            confirmed.add(issue_type)
    if reports or confirmed or decision.handoff:
        outcomes, responses = execute_message(session, engine, reservation, message, context, contexts,
            identified=list(reports.values()), confirmed=sorted(confirmed), handoff=decision.handoff and not (reports or confirmed))
        results.extend(outcomes)
        if len(outcomes) > 1 and all(item.outcome == "ticket_reused" and not item.human_review_required for item in outcomes):
            statuses = [f"{item.ticket.title} ({item.ticket.reference}) is {item.ticket.status.replace('_', ' ')}"
                        for item in outcomes]
            replies.append("I’ve added your update to your existing requests. " + ". ".join(statuses) + ".")
        else:
            cleaning = [i for i, item in enumerate(outcomes) if item.ticket and item.outcome == "ticket_created"
                        and item.issue_type in {"dirty_bathroom", "dirty_apartment", "missing_supplies"}]
            if len(cleaning) > 1:
                replies.append("Housekeeping can review these requests together: " +
                               ", ".join(outcomes[i].ticket.title.lower() for i in cleaning) + ".")
            replies.extend(reply for i, reply in enumerate(responses) if len(cleaning) < 2 or i not in cleaning)
        if decision.handoff and (reports or confirmed):
            results.append(ExecutionResult(issue_type="unknown", rule_id=engine.get_rule("unknown").id,
                                           outcome="human_review_requested", human_review_required=True))
            replies.append("I’ve also asked our support team to join the conversation.")
    if not results and not replies:
        if WITHDRAWAL.search(body) or RELOCATE.search(body):
            return [], []
        if guest_facts(body):
            return [], ["Thanks for sharing that. I’ll take it into account when reviewing your stay."]
        if SOCIAL.fullmatch(body):
            return [], ["You’re welcome." if "thank" in body.lower() else "Hi! How can I help with your stay?"]
        return execute_message(session, engine, reservation, message, context, contexts,
                               identified=decision.identified, confirmed=decision.confirmed)
    return results, replies

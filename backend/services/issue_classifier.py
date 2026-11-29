
import re

from ..playbook_schemas import IssueClassification


# Patterns identify issue signals. They never include user text in API responses.
PATTERNS = {
    "wifi_credentials": r"(?:wi[ -]?fi|network|internet).{0,24}(?:password|credentials|passcode)|(?:password|credentials|passcode).{0,24}(?:wi[ -]?fi|network|internet)",
    "poor_wifi": r"(?:wi[ -]?fi|internet).{0,90}(?:not work|(?:isn|doesn).?t work|slow|weak|unreliable|unstable|down|no signal|keeps dropping|can(?:not|.?t) connect)|(?:can(?:not|.?t)|unable to|won.?t) connect.{0,35}(?:wi[ -]?fi|internet)|\b(?:poor|no|slow|weak|unreliable)\b.{0,10}(?:wi[ -]?fi|internet)|\b(?:wlan|internet).{0,24}(?:geht|funktioniert) (?:immer noch )?nicht",
    "dirty_bathroom": r"bathroom.{0,22}(?:dirty|filthy|unclean|not clean)|(?:dirty|filthy|unclean) bathroom",
    "dirty_apartment": r"\b(?:apartment|flat|room|place|accommodation)\b.{0,22}(?:dirty|filthy|unclean|not clean)|(?:dirty|filthy|unclean) (?:apartment|flat|room|place)\b",
    "missing_supplies": r"(?:towels?|toiletries|soap|shampoo).{0,20}(?:missing|ran out|not provided)|(?:no|missing|need|out of) (?:clean |extra )?(?:towels?|toiletries|soap|shampoo)",
    "broken_shower": r"shower.{0,20}(?:broken|not work|doesn.?t work|won.?t turn on)|broken shower",
    "no_hot_water": r"no hot water|kein warmes wasser|kein warmwasser|\b(?:water|shower)\b.{0,24}(?:only cold|ice cold|stays cold|absolutely freezing|\bis (?:still )?(?:freezing|cold)\b)|hot water.{0,18}(?:not work|doesn.?t work|stopped working|unavailable|not heating|out)",
    "heating_failure": r"(?:heat(?:ing|er)?|radiator).{0,22}(?:broken|not work|doesn.?t work|stopped working|cold|won.?t turn on|is out)|(?:no|broken) heat(?:ing|er)?\b|(?:heizung|heizkörper).{0,20}(?:kalt|geht nicht|funktioniert nicht)",
    "water_leak": r"\b(?:leak(?:s|ing)?|flood(?:s|ed|ing)?|burst pipe|water damage)\b|water.{0,16}(?:dripping|pouring|coming through)",
    "unable_to_enter": r"locked out|(?:can.?t|cannot|unable to) (?:get in(?:side)?|enter|(?:unlock|open) (?:the )?(?:door|lock|key ?box))|(?:access|door|entry|keypad) code.{0,22}(?:not work|doesn.?t work|invalid|wrong)|key ?box.{0,10}empty|backup key ?box.{0,42}access|smart lock.{0,25}(?:not opening|won.?t open|won.?t unlock)|komm(?:e)? nicht (?:rein|in die wohnung)|türcode.{0,18}(?:geht nicht|funktioniert nicht)",
    "lock_failure": r"(?:door|window).{0,24}(?:won.?t lock|doesn.?t lock|cannot lock|can.?t lock|not lock(?:ing)?)|(?:can.?t|cannot|unable to) secure (?:the )?(?:door|window)|(?:door|window).{0,18}(?:won.?t secure|cannot be (?:locked|secured))|(?:broken|faulty) lock|\block is broken\b|can.?t lock (?:the )?(?:door|window)",
    "smoke_alarm": r"\b(?:smoke|fire) (?:alarm|detector)\b",
    "missing_kitchen_equipment": r"(?:kitchen equipment|pans?|pots?|cutlery|utensils?|kettle).{0,20}(?:missing|not provided)|(?:no|missing|need) (?:kitchen equipment|pans?|pots?|cutlery|utensils?|kettle)\b",
    "payment_dispute": r"\b(?:refund|overcharg(?:ed|e)|charged twice|double charg(?:e|ed)|chargeback|cancel(?:lation)?|compensation)\b|deposit.{0,24}(?:not released|held|dispute)|(?:payment|charge).{0,20}(?:dispute|incorrect|wrong)",
    "physical_danger": r"\b(?:fire|flames|smoke|gas leak|carbon monoxide|chemical fumes|exposed wires?|electric shock|sparks?|intruder|physical danger|immediate danger|unconscious)\b(?! (?:alarm|detector))|smell(?:s)? (?:of |like )?gas",
}
COMPILED = {issue: re.compile(pattern, re.IGNORECASE) for issue, pattern in PATTERNS.items()}
CEILING_HAZARD = re.compile(r"\bwater\b.{0,40}\b(?:through|from) (?:the )?ceiling\b", re.I)
BREATHING_EMERGENCY = re.compile(
    r"\b(?:cannot breathe|can['’]?t breathe|struggling to breathe|severe (?:shortness of breath|breathing difficulty)|bekomm(?:e|t) keine luft|starke atemnot)\b", re.I)
GAS_HAZARD = re.compile(r"\b(?:gas leak|gas smell|smell(?:s)? (?:of |like )?gas|gasgeruch|riecht nach gas)\b", re.I)
CLAUSE = re.compile(r"[.!?;\n]+|\b(?:but|however|although)\b|\band\b(?=\s+(?:(?:the|my|our)\s+)?(?:bathroom|wi[ -]?fi|internet|apartment|shower|heater|heating|water|door|window|smoke|fire|no|i|we)\b)", re.I)
RESOLVED = re.compile(
    r"\b(?:fixed|resolved|working (?:now|again)|works (?:now|again)|no longer |"
    r"all good|false alarm|stopped (?:beeping|leaking)|gone now)\b", re.I
)
NEGATED_PREFIX = re.compile(
    r"\b(?:no|not|never|without|there (?:is|are)n.?t)\s+(?:(?:any|a|the|an|actual)\s+)?$",
    re.I,
)
ACTIVE_COUNTERSIGNAL = re.compile(
    r"\b(?:not (?:yet |been )?(?:fixed|resolved)|never (?:fixed|resolved)|"
    r"want (?:it |this )?(?:fixed|resolved)|"
    r"needs? (?:to be )?(?:fixed|resolved)|stopped working|still|again (?:today|now))\b",
    re.I,
)
NEGATED_SYMPTOM = re.compile(
    r"\b(?:not|never)\s+(?:actually\s+)?(?:dirty|filthy|unclean|broken|leaking|beeping|missing)\b",
    re.I,
)
REFERENTIAL_RESOLUTION = re.compile(
    r"^\s*(?:(?:it|that|this)(?:'s|’s| is)?\s+)?(?:now\s+)?"
    r"(?:fixed|resolved|working (?:now|again)|works (?:now|again)|all good)\b",
    re.I,
)
VISIBLE_WIFI = re.compile(r"\b(?:wi[ -]?fi|internet)\b.{0,55}\b(?:is )?visible\b.{0,65}\b(?:cannot|can.?t|unable to) connect(?: to it)?\b", re.I)


def classify_issues(message: str) -> list[IssueClassification]:
    detected = {}
    previous_issues = []
    suppressed = False
    for clause in CLAUSE.split(message):
        if not clause.strip():
            continue
        resolved = RESOLVED.search(clause) and not ACTIVE_COUNTERSIGNAL.search(clause)
        if resolved:
            if len(previous_issues) == 1 and REFERENTIAL_RESOLUTION.search(clause):
                detected.pop(previous_issues[0], None)
            suppressed = True
            previous_issues = []
            continue
        matches = {}
        for issue_type, pattern in COMPILED.items():
            if issue_type == "poor_wifi" and re.search(
                r"\bno (?:wi[ -]?fi|internet) (?:problem|issue)s? (?:anymore|now|any longer)\b", clause, re.I
            ):
                continue
            for match in pattern.finditer(clause):
                prefix = clause[:match.start()]
                matched = match.group()
                if issue_type == "water_leak" and re.search(r"\bgas\s+$", prefix, re.I):
                    continue
                if NEGATED_PREFIX.search(prefix) or NEGATED_SYMPTOM.search(matched) or re.search(
                    r"^\s+(?:is |are |was |were )?not\s+(?:dirty|broken|leaking|beeping)\b",
                    clause[match.end():],
                    re.I,
                ):
                    suppressed = True
                    continue
                matches[issue_type] = match.start()
                break
        if "wifi_credentials" in matches and "poor_wifi" in matches:
            if not re.search(r"\b(?:slow|weak|unreliable|unstable|disconnect|dropping)\b", clause, re.I):
                del matches["poor_wifi"]
        previous_issues = list(matches)
        for issue_type in sorted(matches, key=matches.get):
            detected.setdefault(issue_type, IssueClassification(
                issue_type=issue_type, matched_signals=[issue_type]
            ))
    if "unable_to_enter" not in detected and re.search(r"\bbackup key ?box\b.{0,64}\baccess\b", message, re.I):
        detected["unable_to_enter"] = IssueClassification(issue_type="unable_to_enter", matched_signals=["keybox_access"])
    if {"unable_to_enter", "lock_failure"} <= detected.keys() and not re.search(
        r"(?:can.?t|cannot|won.?t|doesn.?t|unable to) (?:lock|secure)\b|cannot be (?:locked|secured)"
        r"|\b(?:door|window).{0,24}\bnot lock(?:ing)?\b", message, re.I
    ):
        del detected["lock_failure"]
    if "poor_wifi" not in detected and VISIBLE_WIFI.search(message):
        detected["poor_wifi"] = IssueClassification(issue_type="poor_wifi", matched_signals=["poor_wifi"])
    for signal, pattern in (("ceiling_water", CEILING_HAZARD), ("acute_breathing_difficulty", BREATHING_EMERGENCY),
                            ("suspected_gas", GAS_HAZARD)):
        match = pattern.search(message)
        if match and not NEGATED_PREFIX.search(message[:match.start()]) and not re.search(
            r"\b(?:kein(?:en)?|kein(?:en)? weiteren)\s+$", message[:match.start()], re.I
        ):
            detected["physical_danger"] = IssueClassification(issue_type="physical_danger", matched_signals=[signal])
    if not detected and not suppressed:
        return [IssueClassification(issue_type="unknown", matched_signals=[])]
    return list(detected.values())

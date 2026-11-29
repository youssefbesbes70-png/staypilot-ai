"""Constrained public searches. Results are data for staff review only."""
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from urllib.parse import urlsplit, urlunsplit
from ipaddress import ip_address
import re

from ..agents.grounding import INJECTION, PRIVATE
from .operations_errors import OperationError


CITIES = {"berlin": "Berlin", "vienna": "Vienna", "wien": "Vienna"}
ISPS = {"telekom": "Deutsche Telekom", "vodafone": "Vodafone", "o2": "O2"}
MODELS = {"fritzbox-7530": "AVM FRITZ!Box 7530", "fritzbox-7590": "AVM FRITZ!Box 7590"}


def research_query(partners, reservation, case, purpose, *, demo_reference):
    city = CITIES.get(reservation.unit.city.casefold())
    if not city:
        raise OperationError("The unit's public search region has not been verified.", 422)
    if purpose == "laundry":
        country = "Germany" if city == "Berlin" else "Austria"
        return f"self-service laundry Waschsalon in {city}, {country} official location opening hours"
    if reservation.reference != demo_reference or "poor_wifi" not in case.symptoms:
        raise OperationError("This case has no verified provider or equipment identity for external research.", 422)
    if purpose == "outage" and (name := ISPS.get(partners.settings.get("TAVILY_DEMO_ISP", "").lower())):
        return f"{name} fixed broadband official service status {city} current outage"
    if purpose == "equipment" and (name := MODELS.get(partners.settings.get("TAVILY_DEMO_EQUIPMENT", "").lower())):
        return f"{name} official manufacturer Wi-Fi user manual network settings"
    raise OperationError("Verify the provider or exact equipment model before searching.", 422)


def public_url(raw):
    try:
        value = urlsplit(raw)
        host = value.hostname or ""
        if value.scheme != "https" or "." not in host or value.username or value.password or host.endswith((".local", ".internal")):
            return None
        try:
            if not ip_address(host).is_global:
                return None
        except ValueError:
            pass
        if PRIVATE.search(value.path) or INJECTION.search(value.path):
            return None
        return urlunsplit((value.scheme, value.netloc, value.path, "", ""))
    except (TypeError, ValueError):
        return None


def clean_text(raw, limit):
    if not isinstance(raw, str) or INJECTION.search(raw):
        return ""
    return " ".join(PRIVATE.sub("[withheld]", raw).split())[:limit]


def search(partners, query, purpose):
    partners.require("tavily")
    response = partners.post("tavily", "https://api.tavily.com/search",
                             headers={"Authorization": "Bearer " + partners.settings["TAVILY_API_KEY"]},
                             json={"query": query, "search_depth": "basic", "max_results": 4,
                                   "include_answer": False, "include_raw_content": False})
    try:
        results = response.json()["results"]
        if not isinstance(results, list):
            raise ValueError
        seen = set()
        sources = []
        candidates = [item for item in results[:4] if isinstance(item, dict)]
        candidates.sort(key=lambda item: item["score"] if isinstance(item.get("score"), (int, float)) else 0,
                        reverse=True)
        for item in candidates:
            url = public_url(item.get("url", ""))
            title = clean_text(item.get("title"), 160)
            excerpt = clean_text(item.get("content"), 360)
            if purpose == "laundry":
                if url and (urlsplit(url).hostname or "").startswith(("www.yelp.", "yelp.")) and urlsplit(url).path.rstrip("/") == "/search":
                    continue
                city = "Berlin" if "Berlin" in query else "Vienna"
                locality = re.compile(r"\bberlin\b" if city == "Berlin" else r"\b(?:vienna|wien)\b", re.I)
                if not locality.search(title + " " + excerpt) or re.search(
                    r"\b(?:new jersey|berlin\s*,\s*nj|lithuania)\b", title + " " + excerpt, re.I
                ):
                    continue
            if not url or not title or url in seen:
                continue
            seen.add(url)
            sources.append({"title": title, "url": url,
                            "excerpt": excerpt,
                            "region": city if purpose == "laundry" else None,
                            "source_quality": "public search result", "verification": "unverified"})
    except (KeyError, ValueError, TypeError):
        partners.observed("tavily", "temporarily_unavailable")
        raise OperationError("Public research was unavailable. Existing case evidence is unchanged.", 503) from None
    partners.observed("tavily", "verified")
    return {"purpose": purpose, "retrieved_at": datetime.now(UTC).isoformat(),
            "verification": "unverified" if sources else "no usable sources",
            "sources": sources, "query_fingerprint": sha256(query.encode()).hexdigest()}


def fresh_evidence(rows, purpose, query):
    fingerprint = sha256(query.encode()).hexdigest()
    cutoff = datetime.now(UTC) - timedelta(minutes=20)
    return next((row for row in reversed(rows) if row.kind == "external_research"
                 and row.data["purpose"] == purpose and row.data.get("query_fingerprint") == fingerprint
                 and datetime.fromisoformat(row.data["retrieved_at"]) > cutoff), None)

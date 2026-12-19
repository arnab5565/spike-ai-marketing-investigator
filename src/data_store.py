"""Client-scoped data access layer for Google Ads and GA4 fixtures."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


CLIENT_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]+$")


class ClientPermissionError(PermissionError):
    """Raised when a tool or caller attempts to access another client's data."""


def _is_paid_source_medium(source: str, medium: str) -> bool:
    m = (medium or "").lower()
    return m in {"cpc", "ppc", "paid", "paid_social", "paidsocial", "cpm", "display"}


def _is_organic_source_medium(source: str, medium: str) -> bool:
    m = (medium or "").lower()
    return m == "organic"


def _matches_traffic_category(row: dict[str, Any], category: str | None) -> bool:
    if not category or category == "all":
        return True
    src = row.get("session_source", "")
    med = row.get("session_medium", "")
    if category == "paid":
        return _is_paid_source_medium(src, med)
    if category == "google_ads":
        return src.lower() == "google" and med.lower() == "cpc"
    if category == "organic":
        return _is_organic_source_medium(src, med)
    if category == "other":
        return not _is_paid_source_medium(src, med) and not _is_organic_source_medium(src, med)
    raise ValueError(f"Unknown traffic_category: {category}")


def _safe_div(num: float, den: float) -> float | None:
    if den == 0:
        return None
    return round(num / den, 4)


class ClientScopedDataStore:
    """Reads fixture JSON files for a single authorized client_id only."""

    def __init__(self, fixtures_dir: Path, authorized_client_id: str) -> None:
        if not CLIENT_ID_PATTERN.match(authorized_client_id):
            raise ValueError(f"Invalid client_id format: {authorized_client_id!r}")
        self.fixtures_dir = fixtures_dir.resolve()
        self.authorized_client_id = authorized_client_id
        self.client_dir = (self.fixtures_dir / authorized_client_id).resolve()

        # Prevent path traversal outside fixtures_dir
        if self.fixtures_dir not in self.client_dir.parents:
            raise ClientPermissionError("Access denied: invalid client directory path.")
        if not self.client_dir.is_dir():
            raise FileNotFoundError(
                f"Client '{authorized_client_id}' not found in {self.fixtures_dir}"
            )
        self._cache: dict[str, Any] = {}

    def assert_client_scope(self, requested_client_id: str | None) -> None:
        """Enforce in code that no tool call can access another client's data."""
        if requested_client_id is not None and requested_client_id != self.authorized_client_id:
            raise ClientPermissionError(
                f"Permission denied: session is scoped to client '{self.authorized_client_id}', "
                f"cannot access data for '{requested_client_id}'."
            )

    def _load_json(self, filename: str) -> dict[str, Any]:
        if filename not in self._cache:
            target = (self.client_dir / filename).resolve()
            if self.client_dir not in target.parents:
                raise ClientPermissionError("Access denied: path traversal detected.")
            with target.open("r", encoding="utf-8") as f:
                data = json.load(f)
            # Double check file-level client_id matches authorized client
            if isinstance(data, dict) and data.get("client_id") not in (None, self.authorized_client_id):
                raise ClientPermissionError(
                    f"File {filename} belongs to '{data.get('client_id')}', "
                    f"not '{self.authorized_client_id}'."
                )
            self._cache[filename] = data
        return self._cache[filename]

    def load_all_raw(self) -> dict[str, Any]:
        """Load all datasets for the authorized client (used to populate isolated sandbox)."""
        return {
            "meta": self._load_json("meta.json"),
            "ads_campaign_daily": self._load_json("ads_campaign_daily.json").get("rows", []),
            "ads_keyword_daily": self._load_json("ads_keyword_daily.json").get("rows", []),
            "ads_change_history": self._load_json("ads_change_history.json").get("rows", []),
            "ga4_source_medium": self._load_json("ga4_source_medium.json").get("rows", []),
            "ga4_landing_page": self._load_json("ga4_landing_page.json").get("rows", []),
        }

    def get_client_meta(self, requested_client_id: str | None = None) -> dict[str, Any]:
        self.assert_client_scope(requested_client_id)
        return self._load_json("meta.json")

    def query_ads_campaigns(
        self,
        start_date: str,
        end_date: str,
        campaign_name: str | None = None,
        campaign_type: str | None = None,
        device: str | None = None,
        group_by: str = "campaign",
        requested_client_id: str | None = None,
    ) -> dict[str, Any]:
        self.assert_client_scope(requested_client_id)
        data = self._load_json("ads_campaign_daily.json")
        rows = [
            r for r in data.get("rows", [])
            if start_date <= r["date"] <= end_date
            and (not campaign_name or campaign_name.lower() in r["campaign_name"].lower())
            and (not campaign_type or r["campaign_type"].upper() == campaign_type.upper())
            and (not device or r["device"].upper() == device.upper())
        ]

        key_fn = {
            "campaign": lambda r: (r["campaign_name"], r["campaign_type"]),
            "device": lambda r: (r["device"],),
            "campaign_device": lambda r: (r["campaign_name"], r["device"]),
            "date": lambda r: (r["date"],),
            "total": lambda r: ("ALL",),
        }.get(group_by)
        if key_fn is None:
            raise ValueError(f"Unsupported group_by: {group_by}")

        buckets: dict[tuple[Any, ...], dict[str, Any]] = {}
        for r in rows:
            k = key_fn(r)
            if k not in buckets:
                buckets[k] = {
                    "group": " | ".join(str(x) for x in k),
                    "impressions": 0,
                    "clicks": 0,
                    "cost": 0.0,
                    "conversions": 0.0,
                    "conversions_value": 0.0,
                    "is_vals": [],
                    "budget_lost_is_vals": [],
                    "rank_lost_is_vals": [],
                    "row_ids": [],
                }
            b = buckets[k]
            b["impressions"] += r["impressions"]
            b["clicks"] += r["clicks"]
            b["cost"] += r["cost"]
            b["conversions"] += r["conversions"]
            b["conversions_value"] += r["conversions_value"]
            if r.get("search_impression_share") is not None:
                b["is_vals"].append(r["search_impression_share"])
            if r.get("search_budget_lost_impression_share") is not None:
                b["budget_lost_is_vals"].append(r["search_budget_lost_impression_share"])
            if r.get("search_rank_lost_impression_share") is not None:
                b["rank_lost_is_vals"].append(r["search_rank_lost_impression_share"])
            b["row_ids"].append(r["row_id"])

        breakdown = []
        for b in buckets.values():
            cost = round(b["cost"], 2)
            conv = round(b["conversions"], 2)
            val = round(b["conversions_value"], 2)
            clicks = b["clicks"]
            imps = b["impressions"]
            item = {
                "group": b["group"],
                "impressions": imps,
                "clicks": clicks,
                "cost": cost,
                "conversions": conv,
                "conversions_value": val,
                "cpa": round(cost / conv, 2) if conv > 0 else None,
                "ctr": _safe_div(clicks, imps),
                "cvr": _safe_div(conv, clicks),
                "roas": round(val / cost, 2) if cost > 0 else None,
                "avg_search_impression_share": (
                    round(sum(b["is_vals"]) / len(b["is_vals"]), 4) if b["is_vals"] else None
                ),
                "avg_search_budget_lost_is": (
                    round(sum(b["budget_lost_is_vals"]) / len(b["budget_lost_is_vals"]), 4)
                    if b["budget_lost_is_vals"]
                    else None
                ),
                "avg_search_rank_lost_is": (
                    round(sum(b["rank_lost_is_vals"]) / len(b["rank_lost_is_vals"]), 4)
                    if b["rank_lost_is_vals"]
                    else None
                ),
                "row_count": len(b["row_ids"]),
                "sample_row_ids": b["row_ids"][:5],
            }
            breakdown.append(item)

        breakdown.sort(key=lambda x: x["cost"], reverse=True)
        tot_cost = round(sum(r["cost"] for r in rows), 2)
        tot_conv = round(sum(r["conversions"] for r in rows), 2)
        tot_val = round(sum(r["conversions_value"] for r in rows), 2)
        tot_clicks = sum(r["clicks"] for r in rows)
        tot_imps = sum(r["impressions"] for r in rows)

        return {
            "client_id": self.authorized_client_id,
            "currency": data.get("currency", "USD"),
            "filters": {
                "start_date": start_date,
                "end_date": end_date,
                "campaign_name": campaign_name,
                "campaign_type": campaign_type,
                "device": device,
                "group_by": group_by,
            },
            "totals": {
                "impressions": tot_imps,
                "clicks": tot_clicks,
                "cost": tot_cost,
                "conversions": tot_conv,
                "conversions_value": tot_val,
                "cpa": round(tot_cost / tot_conv, 2) if tot_conv > 0 else None,
                "ctr": _safe_div(tot_clicks, tot_imps),
                "cvr": _safe_div(tot_conv, tot_clicks),
                "roas": round(tot_val / tot_cost, 2) if tot_cost > 0 else None,
            },
            "breakdown": breakdown,
            "total_rows_matched": len(rows),
            "source_row_ids": [r["row_id"] for r in rows],
        }

    def query_ads_keywords(
        self,
        start_date: str,
        end_date: str,
        campaign_name: str | None = None,
        keyword: str | None = None,
        match_type: str | None = None,
        device: str | None = None,
        group_by: str = "keyword",
        limit: int = 30,
        requested_client_id: str | None = None,
    ) -> dict[str, Any]:
        self.assert_client_scope(requested_client_id)
        data = self._load_json("ads_keyword_daily.json")
        rows = [
            r for r in data.get("rows", [])
            if start_date <= r["date"] <= end_date
            and (not campaign_name or campaign_name.lower() in r["campaign_name"].lower())
            and (not keyword or keyword.lower() in r["keyword"].lower())
            and (not match_type or r["match_type"].upper() == match_type.upper())
            and (not device or r["device"].upper() == device.upper())
        ]

        key_fn = {
            "keyword": lambda r: (r["campaign_name"], r["keyword"], r["match_type"]),
            "keyword_device": lambda r: (r["campaign_name"], r["keyword"], r["device"]),
            "date": lambda r: (r["date"],),
        }.get(group_by)
        if key_fn is None:
            raise ValueError(f"Unsupported group_by: {group_by}")

        buckets: dict[tuple[Any, ...], dict[str, Any]] = {}
        for r in rows:
            k = key_fn(r)
            if k not in buckets:
                buckets[k] = {
                    "group": " | ".join(str(x) for x in k),
                    "impressions": 0,
                    "clicks": 0,
                    "cost": 0.0,
                    "conversions": 0.0,
                    "conversions_value": 0.0,
                    "row_ids": [],
                }
            b = buckets[k]
            b["impressions"] += r["impressions"]
            b["clicks"] += r["clicks"]
            b["cost"] += r["cost"]
            b["conversions"] += r["conversions"]
            b["conversions_value"] += r["conversions_value"]
            b["row_ids"].append(r["row_id"])

        breakdown = []
        for b in buckets.values():
            cost = round(b["cost"], 2)
            conv = round(b["conversions"], 2)
            val = round(b["conversions_value"], 2)
            breakdown.append({
                "group": b["group"],
                "impressions": b["impressions"],
                "clicks": b["clicks"],
                "cost": cost,
                "conversions": conv,
                "conversions_value": val,
                "cpa": round(cost / conv, 2) if conv > 0 else None,
                "ctr": _safe_div(b["clicks"], b["impressions"]),
                "cvr": _safe_div(conv, b["clicks"]),
                "row_count": len(b["row_ids"]),
                "sample_row_ids": b["row_ids"][:5],
            })
        breakdown.sort(key=lambda x: x["cost"], reverse=True)

        tot_cost = round(sum(r["cost"] for r in rows), 2)
        tot_conv = round(sum(r["conversions"] for r in rows), 2)
        return {
            "client_id": self.authorized_client_id,
            "currency": data.get("currency", "USD"),
            "filters": {
                "start_date": start_date,
                "end_date": end_date,
                "campaign_name": campaign_name,
                "keyword": keyword,
                "match_type": match_type,
                "device": device,
                "group_by": group_by,
            },
            "totals": {
                "impressions": sum(r["impressions"] for r in rows),
                "clicks": sum(r["clicks"] for r in rows),
                "cost": tot_cost,
                "conversions": tot_conv,
                "cpa": round(tot_cost / tot_conv, 2) if tot_conv > 0 else None,
            },
            "breakdown": breakdown[:limit],
            "total_rows_matched": len(rows),
            "source_row_ids": [r["row_id"] for r in rows],
        }

    def query_ads_change_history(
        self,
        start_date: str,
        end_date: str,
        resource_type: str | None = None,
        resource_name: str | None = None,
        requested_client_id: str | None = None,
    ) -> dict[str, Any]:
        self.assert_client_scope(requested_client_id)
        data = self._load_json("ads_change_history.json")
        rows = [
            r for r in data.get("rows", [])
            if start_date <= r["timestamp_utc"][:10] <= end_date
            and (not resource_type or r["resource_type"].upper() == resource_type.upper())
            and (not resource_name or resource_name.lower() in r["resource_name"].lower())
        ]
        return {
            "client_id": self.authorized_client_id,
            "filters": {
                "start_date": start_date,
                "end_date": end_date,
                "resource_type": resource_type,
                "resource_name": resource_name,
            },
            "events": rows,
            "total_events": len(rows),
        }

    def query_ga4_source_medium(
        self,
        start_date: str,
        end_date: str,
        traffic_category: str = "all",
        session_source: str | None = None,
        session_medium: str | None = None,
        group_by: str = "source_medium",
        requested_client_id: str | None = None,
    ) -> dict[str, Any]:
        self.assert_client_scope(requested_client_id)
        data = self._load_json("ga4_source_medium.json")
        rows = [
            r for r in data.get("rows", [])
            if start_date <= r["date"] <= end_date
            and _matches_traffic_category(r, traffic_category)
            and (not session_source or session_source.lower() in r["session_source"].lower())
            and (not session_medium or session_medium.lower() in r["session_medium"].lower())
        ]

        key_fn = {
            "source_medium": lambda r: (r["session_source"], r["session_medium"]),
            "date": lambda r: (r["date"],),
            "total": lambda r: ("ALL",),
        }.get(group_by)
        if key_fn is None:
            raise ValueError(f"Unsupported group_by: {group_by}")

        buckets: dict[tuple[Any, ...], dict[str, Any]] = {}
        for r in rows:
            k = key_fn(r)
            if k not in buckets:
                buckets[k] = {
                    "group": " / ".join(str(x) for x in k),
                    "sessions": 0,
                    "total_users": 0,
                    "engaged_sessions": 0,
                    "key_event_conversions": 0.0,
                    "purchase_revenue": 0.0,
                    "row_ids": [],
                }
            b = buckets[k]
            b["sessions"] += r["sessions"]
            b["total_users"] += r["total_users"]
            b["engaged_sessions"] += r["engaged_sessions"]
            b["key_event_conversions"] += r["key_event_conversions"]
            b["purchase_revenue"] += r["purchase_revenue"]
            b["row_ids"].append(r["row_id"])

        breakdown = []
        for b in buckets.values():
            sess = b["sessions"]
            conv = round(b["key_event_conversions"], 2)
            rev = round(b["purchase_revenue"], 2)
            breakdown.append({
                "group": b["group"],
                "sessions": sess,
                "total_users": b["total_users"],
                "engaged_sessions": b["engaged_sessions"],
                "engagement_rate": _safe_div(b["engaged_sessions"], sess),
                "key_event_conversions": conv,
                "purchase_revenue": rev,
                "cvr": _safe_div(conv, sess),
                "row_count": len(b["row_ids"]),
                "sample_row_ids": b["row_ids"][:5],
            })
        breakdown.sort(key=lambda x: x["sessions"], reverse=True)

        tot_sess = sum(r["sessions"] for r in rows)
        tot_conv = round(sum(r["key_event_conversions"] for r in rows), 2)
        tot_rev = round(sum(r["purchase_revenue"] for r in rows), 2)
        return {
            "client_id": self.authorized_client_id,
            "ga4_property": data.get("ga4_property"),
            "currency": data.get("currency", "USD"),
            "filters": {
                "start_date": start_date,
                "end_date": end_date,
                "traffic_category": traffic_category,
                "session_source": session_source,
                "session_medium": session_medium,
                "group_by": group_by,
            },
            "totals": {
                "sessions": tot_sess,
                "total_users": sum(r["total_users"] for r in rows),
                "engaged_sessions": sum(r["engaged_sessions"] for r in rows),
                "key_event_conversions": tot_conv,
                "purchase_revenue": tot_rev,
                "cvr": _safe_div(tot_conv, tot_sess),
            },
            "breakdown": breakdown,
            "total_rows_matched": len(rows),
            "source_row_ids": [r["row_id"] for r in rows],
        }

    def query_ga4_landing_pages(
        self,
        start_date: str,
        end_date: str,
        traffic_category: str = "all",
        session_source: str | None = None,
        session_medium: str | None = None,
        landing_page: str | None = None,
        group_by: str = "landing_page",
        limit: int = 30,
        requested_client_id: str | None = None,
    ) -> dict[str, Any]:
        self.assert_client_scope(requested_client_id)
        data = self._load_json("ga4_landing_page.json")
        rows = [
            r for r in data.get("rows", [])
            if start_date <= r["date"] <= end_date
            and _matches_traffic_category(r, traffic_category)
            and (not session_source or session_source.lower() in r["session_source"].lower())
            and (not session_medium or session_medium.lower() in r["session_medium"].lower())
            and (not landing_page or landing_page.lower() in r["landing_page"].lower())
        ]

        key_fn = {
            "landing_page": lambda r: (r["landing_page"],),
            "source_medium_landing_page": lambda r: (
                f"{r['session_source']}/{r['session_medium']}",
                r["landing_page"],
            ),
            "date": lambda r: (r["date"],),
        }.get(group_by)
        if key_fn is None:
            raise ValueError(f"Unsupported group_by: {group_by}")

        buckets: dict[tuple[Any, ...], dict[str, Any]] = {}
        for r in rows:
            k = key_fn(r)
            if k not in buckets:
                buckets[k] = {
                    "group": " | ".join(str(x) for x in k),
                    "sessions": 0,
                    "total_users": 0,
                    "engaged_sessions": 0,
                    "key_event_conversions": 0.0,
                    "purchase_revenue": 0.0,
                    "row_ids": [],
                }
            b = buckets[k]
            b["sessions"] += r["sessions"]
            b["total_users"] += r["total_users"]
            b["engaged_sessions"] += r["engaged_sessions"]
            b["key_event_conversions"] += r["key_event_conversions"]
            b["purchase_revenue"] += r["purchase_revenue"]
            b["row_ids"].append(r["row_id"])

        breakdown = []
        for b in buckets.values():
            sess = b["sessions"]
            conv = round(b["key_event_conversions"], 2)
            rev = round(b["purchase_revenue"], 2)
            breakdown.append({
                "group": b["group"],
                "sessions": sess,
                "total_users": b["total_users"],
                "engaged_sessions": b["engaged_sessions"],
                "engagement_rate": _safe_div(b["engaged_sessions"], sess),
                "key_event_conversions": conv,
                "purchase_revenue": rev,
                "cvr": _safe_div(conv, sess),
                "row_count": len(b["row_ids"]),
                "sample_row_ids": b["row_ids"][:5],
            })
        breakdown.sort(key=lambda x: x["sessions"], reverse=True)

        tot_sess = sum(r["sessions"] for r in rows)
        tot_conv = round(sum(r["key_event_conversions"] for r in rows), 2)
        tot_rev = round(sum(r["purchase_revenue"] for r in rows), 2)
        return {
            "client_id": self.authorized_client_id,
            "ga4_property": data.get("ga4_property"),
            "currency": data.get("currency", "USD"),
            "filters": {
                "start_date": start_date,
                "end_date": end_date,
                "traffic_category": traffic_category,
                "session_source": session_source,
                "session_medium": session_medium,
                "landing_page": landing_page,
                "group_by": group_by,
            },
            "totals": {
                "sessions": tot_sess,
                "key_event_conversions": tot_conv,
                "purchase_revenue": tot_rev,
                "cvr": _safe_div(tot_conv, tot_sess),
            },
            "breakdown": breakdown[:limit],
            "total_rows_matched": len(rows),
            "source_row_ids": [r["row_id"] for r in rows],
        }

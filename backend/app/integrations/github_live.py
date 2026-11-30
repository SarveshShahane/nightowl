"""Live GitHub REST adapter, notification/repo sync, and webhook ingestion."""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
from datetime import datetime, timezone
from typing import Any, Callable

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.core import constants as C
from app.core.config.settings import settings
from app.core.security.crypto import decrypt_token
from app.db.models import Action, Conversation, Event, Integration, Memory, Message, Task, User
from app.db.session import SessionLocal
from app.integrations.adapters import GitHubAdapter
from app.integrations.base import (
    ExternalEffect,
    ProviderRateLimited,
    ProviderRejected,
    ProviderTimeout,
)
from app.integrations.mock import record_live_effect
from app.observability import audit

log = logging.getLogger("nightowl.github")

GITHUB_API_BASE = "https://api.github.com"
GITHUB_SCOPES = ["notifications", "repo:read", "issues:write", "pull_requests:read"]

_CLIENT_FACTORY: Callable[[], httpx.Client] = lambda: httpx.Client(timeout=15.0)
_ISSUE_NUM_RE = re.compile(r"/(?:issues|pulls)/(\d+)(?:$|[/?#])")


def set_http_client_factory(factory: Callable[[], httpx.Client] | None) -> None:
    """Override httpx client creation (used cleanly by tests with MockTransport)."""
    global _CLIENT_FACTORY
    _CLIENT_FACTORY = factory or (lambda: httpx.Client(timeout=15.0))


def _load_github_token(user_id: str | None = None) -> str:
    settings.reload_integration_env()
    token = ""
    with SessionLocal() as db:
        stmt = select(Integration).where(Integration.provider == "github")
        if user_id:
            stmt = stmt.where(Integration.user_id == user_id)
        conn = db.scalar(stmt)
        if conn and conn.encrypted_refresh_token:
            token = decrypt_token(conn.encrypted_refresh_token) or ""
    if not token:
        token = settings.github_token.strip()
    if not token:
        raise ProviderRejected(
            "GITHUB_TOKEN is not configured. Add a GitHub token to backend/app/.env."
        )
    return token


def has_github_credentials(db: Session, user_id: str) -> bool:
    settings.reload_integration_env()
    conn = db.scalar(
        select(Integration).where(
            Integration.user_id == user_id,
            Integration.provider == "github",
        )
    )
    return bool((conn and conn.encrypted_refresh_token) or settings.github_token.strip())


def _github_api(
    method: str,
    path_or_url: str,
    *,
    token: str,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    allow_statuses: tuple[int, ...] = (),
) -> httpx.Response:
    url = (
        path_or_url
        if path_or_url.startswith("https://")
        else f"{GITHUB_API_BASE}/{path_or_url.lstrip('/')}"
    )
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "NightOwl-Agent/0.1",
    }
    try:
        with _CLIENT_FACTORY() as client:
            resp = client.request(method, url, headers=headers, params=params, json=json_body)
    except httpx.TimeoutException as exc:
        raise ProviderTimeout(f"GitHub {method} {url} timed out: {exc}") from exc
    except httpx.HTTPError as exc:
        raise ProviderTimeout(f"GitHub {method} {url} transport error: {exc}") from exc

    if resp.status_code in allow_statuses:
        return resp
    if resp.status_code == 429 or (
        resp.status_code == 403 and resp.headers.get("X-RateLimit-Remaining") == "0"
    ):
        retry_after = int(resp.headers.get("Retry-After", "60") or 60)
        raise ProviderRateLimited("GitHub API rate limit exceeded", retry_after)
    if resp.status_code >= 400:
        raise ProviderRejected(f"GitHub API HTTP {resp.status_code}: {resp.text[:220]}")
    return resp


def verify_github_connection(
    *,
    token: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Verify GITHUB_TOKEN against GET /user and return authenticated handle info."""
    resolved = token or _load_github_token(user_id)
    resp = _github_api("GET", "/user", token=resolved)
    data = resp.json() or {}
    return {
        "ok": True,
        "login": data.get("login"),
        "name": data.get("name"),
        "email": data.get("email"),
        "html_url": data.get("html_url"),
    }


def verify_github_webhook_signature(*, body_bytes: bytes, signature: str | None) -> bool:
    secret = settings.github_webhook_secret.strip()
    if not secret:
        return True
    if not signature or not signature.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


class LiveGitHubAdapter(GitHubAdapter):
    """Real GitHub REST API adapter supporting PR/issue comments, issue creation, and read verification."""

    def __init__(self, *, user_id: str | None = None) -> None:
        super().__init__()
        self.user_id = user_id

    def apply(
        self,
        kind: str,
        *,
        external_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> ExternalEffect:
        if kind not in self.capabilities():
            raise ProviderRejected(f"github cannot perform {kind}")
        normalized = self.normalize(kind, payload)

        cached = self.state.find_by_idempotency(idempotency_key)
        if cached:
            return ExternalEffect(
                provider=self.provider,
                kind=kind,
                external_id=cached["external_id"],
                applied=True,
                detail={"deduplicated": True, **cached["payload"]},
            )

        token = _load_github_token(self.user_id)
        repo = str(normalized["repo"]).strip()

        if kind == C.ACTION_CREATE_COMMENT:
            issue_number = (
                normalized.get("issue_number")
                or normalized.get("number")
                or normalized.get("pr_number")
            )
            comment_body = str(
                normalized.get("body") if normalized.get("body") is not None else normalized.get("text") or ""
            ).strip()
            if not issue_number or not comment_body:
                raise ProviderRejected("GitHub create_comment requires issue_number and body")

            resp = _github_api(
                "POST",
                f"/repos/{repo}/issues/{int(issue_number)}/comments",
                token=token,
                json_body={"body": comment_body},
            )
            data = resp.json() or {}
            comment_id = data.get("id") or external_id
            real_id = f"{repo}#comment:{comment_id}"
            stored = {
                "repo": repo,
                "issue_number": int(issue_number),
                "comment_id": comment_id,
                "body": str(data.get("body") or comment_body),
                "html_url": data.get("html_url"),
            }
            record_live_effect(self.provider, kind, real_id, idempotency_key, stored)
            return ExternalEffect(
                provider=self.provider,
                kind=kind,
                external_id=real_id,
                applied=True,
                detail=stored,
            )

        if kind == C.ACTION_APPROVE_PR:
            issue_number = int(normalized["issue_number"])
            body = str(normalized.get("body") or "").strip()
            merge = bool(normalized.get("merge", True))
            merge_method = str(normalized.get("merge_method") or "merge").lower()

            pr_resp = _github_api("GET", f"/repos/{repo}/pulls/{issue_number}", token=token)
            pr_data = pr_resp.json() or {}
            if pr_data.get("merged"):
                real_id = f"{repo}#pr:{issue_number}:approve"
                stored = {
                    "repo": repo,
                    "issue_number": issue_number,
                    "body": body,
                    "merge": merge,
                    "merged": True,
                    "already_merged": True,
                    "state": "closed",
                    "review_state": "APPROVED",
                    "html_url": pr_data.get("html_url"),
                }
                record_live_effect(self.provider, kind, real_id, idempotency_key, stored)
                return ExternalEffect(
                    provider=self.provider,
                    kind=kind,
                    external_id=real_id,
                    applied=True,
                    detail=stored,
                )

            review_resp = _github_api(
                "POST",
                f"/repos/{repo}/pulls/{issue_number}/reviews",
                token=token,
                json_body={
                    "event": "APPROVE",
                    "body": body or "Approved via NightOwl.",
                },
                allow_statuses=(422,),
            )
            review_state: str | None = None
            review_id: Any = None
            if review_resp.status_code < 400:
                rdata = review_resp.json() or {}
                review_state = str(rdata.get("state") or "APPROVED")
                review_id = rdata.get("id")
            elif not merge:
                raise ProviderRejected(
                    f"GitHub API HTTP {review_resp.status_code}: {review_resp.text[:220]}"
                )
            elif body:
                # GitHub blocks self-PR approvals (422), so leave the review comment before merging.
                _github_api(
                    "POST",
                    f"/repos/{repo}/issues/{issue_number}/comments",
                    token=token,
                    json_body={"body": body},
                    allow_statuses=(403, 404),
                )

            merged = False
            merge_sha: str | None = None
            if merge:
                merge_payload: dict[str, Any] = {"merge_method": merge_method}
                if body:
                    merge_payload["commit_message"] = body
                merge_resp = _github_api(
                    "PUT",
                    f"/repos/{repo}/pulls/{issue_number}/merge",
                    token=token,
                    json_body=merge_payload,
                )
                mdata = merge_resp.json() or {}
                merged = bool(mdata.get("merged", True))
                merge_sha = mdata.get("sha")

            real_id = f"{repo}#pr:{issue_number}:approve"
            stored = {
                "repo": repo,
                "issue_number": issue_number,
                "body": body,
                "merge": merge,
                "merged": merged,
                "state": "closed" if merged else str(pr_data.get("state") or "open"),
                "review_state": review_state or ("MERGED" if merged else "APPROVED"),
                "review_id": review_id,
                "merge_sha": merge_sha,
                "html_url": pr_data.get("html_url"),
            }
            record_live_effect(self.provider, kind, real_id, idempotency_key, stored)
            return ExternalEffect(
                provider=self.provider,
                kind=kind,
                external_id=real_id,
                applied=True,
                detail=stored,
            )

        if kind == C.ACTION_REJECT_PR:
            issue_number = int(normalized["issue_number"])
            body = str(normalized.get("body") or "Requesting changes / closing pull request.").strip()
            close = bool(normalized.get("close", True))

            pr_resp = _github_api("GET", f"/repos/{repo}/pulls/{issue_number}", token=token)
            pr_data = pr_resp.json() or {}

            review_resp = _github_api(
                "POST",
                f"/repos/{repo}/pulls/{issue_number}/reviews",
                token=token,
                json_body={"event": "REQUEST_CHANGES", "body": body},
                allow_statuses=(422,),
            )
            review_state = "CHANGES_REQUESTED"
            review_id: Any = None
            comment_posted = False
            if review_resp.status_code < 400:
                rdata = review_resp.json() or {}
                review_state = str(rdata.get("state") or "CHANGES_REQUESTED")
                review_id = rdata.get("id")
            elif body:
                # Self-PRs cannot receive REQUEST_CHANGES reviews on GitHub; record the rejection reason as a comment.
                _github_api(
                    "POST",
                    f"/repos/{repo}/issues/{issue_number}/comments",
                    token=token,
                    json_body={"body": body},
                )
                review_state = "COMMENTED"
                comment_posted = True

            pr_state = str(pr_data.get("state") or "open")
            if close and pr_state.lower() != "closed":
                close_resp = _github_api(
                    "PATCH",
                    f"/repos/{repo}/pulls/{issue_number}",
                    token=token,
                    json_body={"state": "closed"},
                )
                cdata = close_resp.json() or {}
                pr_state = str(cdata.get("state") or "closed")

            real_id = f"{repo}#pr:{issue_number}:reject"
            stored = {
                "repo": repo,
                "issue_number": issue_number,
                "body": body,
                "close": close,
                "merged": False,
                "state": pr_state,
                "review_state": review_state,
                "review_id": review_id,
                "comment_posted": comment_posted,
                "html_url": pr_data.get("html_url"),
            }
            record_live_effect(self.provider, kind, real_id, idempotency_key, stored)
            return ExternalEffect(
                provider=self.provider,
                kind=kind,
                external_id=real_id,
                applied=True,
                detail=stored,
            )

        # ACTION_CREATE_TASK when invoked explicitly on GitHub adapter creates an issue.
        title = str(normalized.get("title") or "Untitled task")[:240]
        body = str(normalized.get("description") or normalized.get("body") or "")
        resp = _github_api(
            "POST",
            f"/repos/{repo}/issues",
            token=token,
            json_body={"title": title, "body": body},
        )
        data = resp.json() or {}
        num = data.get("number") or external_id
        real_id = f"{repo}#issue:{num}"
        stored = {
            "repo": repo,
            "issue_number": num,
            "title": str(data.get("title") or title),
            "body": str(data.get("body") or body),
            "html_url": data.get("html_url"),
        }
        record_live_effect(self.provider, kind, real_id, idempotency_key, stored)
        return ExternalEffect(
            provider=self.provider,
            kind=kind,
            external_id=real_id,
            applied=True,
            detail=stored,
        )

    def read(self, kind: str, external_id: str) -> dict[str, Any] | None:
        token = _load_github_token(self.user_id)
        if "#pr:" in external_id:
            repo, pr_part = external_id.split("#pr:", 1)
            pr_num = pr_part.split(":", 1)[0]
            resp = _github_api(
                "GET",
                f"/repos/{repo}/pulls/{pr_num}",
                token=token,
                allow_statuses=(404,),
            )
            if resp.status_code == 404:
                return None
            data = resp.json() or {}
            reviews_resp = _github_api(
                "GET",
                f"/repos/{repo}/pulls/{pr_num}/reviews",
                token=token,
                allow_statuses=(404,),
            )
            reviews = reviews_resp.json() if reviews_resp.status_code == 200 else []
            review_states = [
                str(r.get("state") or "")
                for r in (reviews or [])
                if isinstance(r, dict) and r.get("state")
            ]
            comment_posted = False
            if kind == C.ACTION_REJECT_PR and "CHANGES_REQUESTED" not in review_states:
                comments_resp = _github_api(
                    "GET",
                    f"/repos/{repo}/issues/{pr_num}/comments",
                    token=token,
                    allow_statuses=(404,),
                )
                if comments_resp.status_code == 200:
                    comment_posted = bool(comments_resp.json())
            return {
                "external_id": external_id,
                "payload": {
                    "repo": repo,
                    "issue_number": data.get("number") or pr_num,
                    "state": str(data.get("state") or ""),
                    "merged": bool(data.get("merged")),
                    "review_states": review_states,
                    "comment_posted": comment_posted,
                    "html_url": data.get("html_url"),
                },
            }
        if "#comment:" in external_id:
            repo, comment_id = external_id.split("#comment:", 1)
            resp = _github_api(
                "GET",
                f"/repos/{repo}/issues/comments/{comment_id}",
                token=token,
                allow_statuses=(404,),
            )
            if resp.status_code == 404:
                return None
            data = resp.json() or {}
            return {
                "external_id": external_id,
                "payload": {
                    "repo": repo,
                    "comment_id": data.get("id") or comment_id,
                    "body": str(data.get("body") or ""),
                },
            }
        if "#issue:" in external_id:
            repo, issue_num = external_id.split("#issue:", 1)
            resp = _github_api(
                "GET",
                f"/repos/{repo}/issues/{issue_num}",
                token=token,
                allow_statuses=(404,),
            )
            if resp.status_code == 404:
                return None
            data = resp.json() or {}
            return {
                "external_id": external_id,
                "payload": {
                    "repo": repo,
                    "issue_number": data.get("number") or issue_num,
                    "title": str(data.get("title") or ""),
                    "body": str(data.get("body") or ""),
                },
            }
        return super().read(kind, external_id)


# --------------------------------------------------------------------------
# Inbound GitHub sync & webhook helpers
# --------------------------------------------------------------------------
def _extract_issue_number(api_url: str | None) -> int | None:
    if not api_url:
        return None
    m = _ISSUE_NUM_RE.search(api_url)
    return int(m.group(1)) if m else None


def _ingest_pr_record(
    db: Session,
    user: User,
    *,
    known_ids: set[str],
    repo: str,
    number: int | None,
    title: str,
    body_text: str,
    author_login: str | None,
    author_name: str | None,
    created_at: str,
    my_login: str,
    state: str = "open",
    html_url: str | None = None,
    ext_id: str | None = None,
    reason: str | None = None,
) -> bool:
    """Ingest a single Pull Request / issue event once, tagging self-authored items outbound."""
    from app.events.ingest import ingest

    resolved_id = ext_id or f"gh:{repo}:pr:{number}"
    if not resolved_id or resolved_id in known_ids:
        return False
    is_self = bool(author_login and my_login and author_login.lower() == my_login)
    rendered_body = (body_text or "").strip() or f"[{state} PR #{number}] {title}"
    if html_url and html_url not in rendered_body:
        rendered_body = f"{rendered_body}\n{html_url}"
    _, created = ingest(
        db,
        user,
        source="github",
        payload={
            "id": resolved_id,
            "repo": repo,
            "number": number,
            "author": author_login or repo or "github",
            "from_name": author_name or author_login,
            "title": f"{repo}#{number}: {title}" if (repo and number and f"#{number}" not in title) else (f"{repo}: {title}" if repo else title),
            "body": rendered_body,
            "created_at": created_at,
            "direction": "outbound" if is_self else "inbound",
            "reason": reason,
            "state": state,
            "html_url": html_url,
            "event_type": "github.pull_request",
        },
    )
    if created:
        known_ids.add(resolved_id)
    return created


def sync_github_activity(
    db: Session,
    user: User,
    *,
    max_results: int = 20,
    process: bool = True,
) -> dict[str, Any]:
    """Pull GitHub notifications, open/recent PRs involving the user, and watched repo activity."""
    from app.events.ingest import ingest
    from app.orchestrator import Orchestrator

    token = _load_github_token(user.id)
    me = verify_github_connection(token=token, user_id=user.id)
    my_login = str(me.get("login") or "").lower()

    gh_conn = db.scalar(
        select(Integration).where(
            Integration.user_id == user.id,
            Integration.provider == "github",
        )
    )
    # Don't filter /notifications by sync_cursor on manual sync so existing/authored PRs
    # aren't hidden behind a prior cursor; Event.external_id guarantees idempotency.
    notif_params: dict[str, Any] = {"all": "true", "per_page": max(1, min(max_results, 50))}
    if not process and gh_conn and gh_conn.sync_cursor and not str(gh_conn.sync_cursor).startswith("{"):
        notif_params["since"] = gh_conn.sync_cursor

    notif_resp = _github_api("GET", "/notifications", token=token, params=notif_params)
    notifications = notif_resp.json() or []

    known_ids = set(
        db.scalars(
            select(Event.external_id).where(
                Event.user_id == user.id,
                Event.source == "github",
            )
        )
    )

    fetched = len(notifications)
    ingested = 0

    for item in notifications[:max_results]:
        repo_full = str((item.get("repository") or {}).get("full_name") or "").strip()
        subj = item.get("subject") or {}
        subj_type = str(subj.get("type") or "notification")
        title = str(subj.get("title") or "GitHub notification")
        subj_url = str(subj.get("url") or "")
        comment_url = str(subj.get("latest_comment_url") or subj_url)
        issue_num = _extract_issue_number(subj_url)
        updated_at = str(item.get("updated_at") or datetime.now(timezone.utc).isoformat())

        author_login: str | None = None
        author_name: str | None = None
        body_text = f"[{item.get('reason') or 'update'}] {title}"
        ext_id = f"notif:{item.get('id')}:{updated_at}"
        pr_state = "open"
        html_url: str | None = None

        if comment_url.startswith(f"{GITHUB_API_BASE}/"):
            detail_resp = _github_api("GET", comment_url, token=token, allow_statuses=(404, 410))
            if detail_resp.status_code == 200:
                detail = detail_resp.json() or {}
                user_obj = detail.get("user") or {}
                author_login = str(user_obj.get("login") or "") or None
                author_name = str(user_obj.get("name") or author_login or "") or None
                pr_state = str(detail.get("state") or pr_state)
                html_url = detail.get("html_url")
                if detail.get("id"):
                    if comment_url == subj_url and issue_num and subj_type == "PullRequest":
                        ext_id = f"gh:{repo_full}:pr:{issue_num}"
                    else:
                        ext_id = f"gh:{repo_full}:{detail['id']}"
                if detail.get("body"):
                    body_text = str(detail["body"])

        is_pr_or_issue = subj_type in ("PullRequest", "Issue")
        if is_pr_or_issue and pr_state in ("closed", "merged") and item.get("reason") == "author":
            continue
        if author_login and my_login and author_login.lower() == my_login and not is_pr_or_issue:
            continue
        if ext_id in known_ids:
            continue

        if is_pr_or_issue:
            if _ingest_pr_record(
                db,
                user,
                known_ids=known_ids,
                repo=repo_full,
                number=issue_num,
                title=title,
                body_text=body_text,
                author_login=author_login,
                author_name=author_name,
                created_at=updated_at,
                my_login=my_login,
                state=pr_state,
                html_url=html_url,
                ext_id=ext_id,
                reason=item.get("reason"),
            ):
                ingested += 1
        else:
            _, created = ingest(
                db,
                user,
                source="github",
                payload={
                    "id": ext_id,
                    "repo": repo_full,
                    "number": issue_num,
                    "author": author_login or repo_full or "github",
                    "from_name": author_name,
                    "title": f"{repo_full}: {title}" if repo_full else title,
                    "body": body_text,
                    "created_at": updated_at,
                    "reason": item.get("reason"),
                    "event_type": f"github.{subj_type.lower()}",
                },
            )
            if created:
                ingested += 1
                known_ids.add(ext_id)

    # Discover active/open PRs involving the user or opened on repos they own/collaborate on.
    if my_login:
        for search_q in (f"is:pr is:open involves:{my_login}", f"is:pr is:open user:{my_login}"):
            search_resp = _github_api(
                "GET",
                "/search/issues",
                token=token,
                params={
                    "q": search_q,
                    "sort": "updated",
                    "order": "desc",
                    "per_page": min(max_results, 15),
                },
                allow_statuses=(403, 404, 422),
            )
            if search_resp.status_code != 200:
                continue
            for pr_item in (search_resp.json() or {}).get("items") or []:
                fetched += 1
                repo_url = str(pr_item.get("repository_url") or "")
                repo_full = repo_url.split("/repos/", 1)[-1] if "/repos/" in repo_url else ""
                if not repo_full:
                    html_u = str(pr_item.get("html_url") or "")
                    if "github.com/" in html_u:
                        parts = html_u.split("github.com/", 1)[1].split("/")
                        if len(parts) >= 2:
                            repo_full = f"{parts[0]}/{parts[1]}"
                user_obj = pr_item.get("user") or {}
                if _ingest_pr_record(
                    db,
                    user,
                    known_ids=known_ids,
                    repo=repo_full,
                    number=pr_item.get("number"),
                    title=str(pr_item.get("title") or "Pull Request"),
                    body_text=str(pr_item.get("body") or ""),
                    author_login=str(user_obj.get("login") or "") or None,
                    author_name=str(user_obj.get("name") or user_obj.get("login") or "") or None,
                    created_at=str(pr_item.get("updated_at") or pr_item.get("created_at") or datetime.now(timezone.utc).isoformat()),
                    my_login=my_login,
                    state=str(pr_item.get("state") or "open"),
                    html_url=pr_item.get("html_url"),
                ):
                    ingested += 1

    # Scan explicitly watched repos (`GITHUB_REPOS`) plus recently updated accessible repos with open items.
    watched_repos = [r.strip() for r in settings.github_repos if r.strip() and "/" in r]
    discovered_repos: list[str] = list(watched_repos)
    repos_resp = _github_api(
        "GET",
        "/user/repos",
        token=token,
        params={
            "sort": "updated",
            "per_page": 20,
            "affiliation": "owner,collaborator,organization_member",
        },
        allow_statuses=(403, 404),
    )
    if repos_resp.status_code == 200:
        for repo_obj in repos_resp.json() or []:
            fn = str(repo_obj.get("full_name") or "").strip()
            if fn and fn not in discovered_repos and int(repo_obj.get("open_issues_count") or 0) > 0:
                discovered_repos.append(fn)

    for repo in discovered_repos[:15]:
        pulls_resp = _github_api(
            "GET",
            f"/repos/{repo}/pulls",
            token=token,
            params={"state": "open", "sort": "updated", "direction": "desc", "per_page": min(max_results, 15)},
            allow_statuses=(403, 404),
        )
        if pulls_resp.status_code == 200:
            for pr in pulls_resp.json() or []:
                fetched += 1
                user_obj = pr.get("user") or {}
                if _ingest_pr_record(
                    db,
                    user,
                    known_ids=known_ids,
                    repo=repo,
                    number=pr.get("number"),
                    title=str(pr.get("title") or "Pull Request"),
                    body_text=str(pr.get("body") or ""),
                    author_login=str(user_obj.get("login") or "") or None,
                    author_name=str(user_obj.get("name") or user_obj.get("login") or "") or None,
                    created_at=str(pr.get("updated_at") or pr.get("created_at") or datetime.now(timezone.utc).isoformat()),
                    my_login=my_login,
                    state=str(pr.get("state") or "open"),
                    html_url=pr.get("html_url"),
                ):
                    ingested += 1

        if repo not in watched_repos:
            continue

        comments_resp = _github_api(
            "GET",
            f"/repos/{repo}/issues/comments",
            token=token,
            params={
                "sort": "updated",
                "direction": "desc",
                "per_page": min(max_results, 15),
                **({"since": gh_conn.sync_cursor} if gh_conn and gh_conn.sync_cursor else {}),
            },
            allow_statuses=(404,),
        )
        if comments_resp.status_code != 200:
            continue
        for cmt in comments_resp.json() or []:
            fetched += 1
            user_obj = cmt.get("user") or {}
            author_login = str(user_obj.get("login") or "")
            if my_login and author_login.lower() == my_login:
                continue
            ext_id = f"gh:{repo}:{cmt.get('id')}"
            if ext_id in known_ids:
                continue
            issue_num = _extract_issue_number(cmt.get("issue_url"))
            _, created = ingest(
                db,
                user,
                source="github",
                payload={
                    "id": ext_id,
                    "repo": repo,
                    "number": issue_num,
                    "author": author_login or repo,
                    "title": f"{repo}#{issue_num}" if issue_num else repo,
                    "body": str(cmt.get("body") or ""),
                    "created_at": cmt.get("updated_at") or cmt.get("created_at"),
                    "event_type": "github.issue_comment",
                },
            )
            if created:
                ingested += 1
                known_ids.add(ext_id)

    now = datetime.now(timezone.utc)
    if gh_conn is None:
        gh_conn = Integration(user_id=user.id, provider="github")
        db.add(gh_conn)
    gh_conn.account_email = f"@{me.get('login')}" if me.get("login") else "github"
    gh_conn.scopes = list(GITHUB_SCOPES)
    gh_conn.status = C.INTEGRATION_CONNECTED
    gh_conn.mode = "live"
    gh_conn.health_note = None
    gh_conn.last_sync_at = now
    gh_conn.sync_cursor = now.isoformat()
    db.commit()

    processed = 0
    if process and ingested > 0:
        results = Orchestrator(db, user).process_pending(limit=max(10, ingested))
        processed = len(results)

    return {
        "fetched": fetched,
        "new_events": ingested,
        "processed": processed,
        "account": gh_conn.account_email,
    }


def ingest_github_webhook_payload(
    db: Session,
    user: User,
    event_name: str,
    payload: dict[str, Any],
) -> tuple[Event | None, bool]:
    """Ingest a GitHub webhook delivery (`issues`, `issue_comment`, `pull_request`, `pull_request_review*`)."""
    from app.events.ingest import ingest

    repo = str((payload.get("repository") or {}).get("full_name") or "").strip()
    sender_login = str((payload.get("sender") or {}).get("login") or "").strip()

    if event_name == "issue_comment":
        comment = payload.get("comment") or {}
        issue = payload.get("issue") or {}
        return ingest(
            db,
            user,
            source="github",
            payload={
                "id": f"gh:{repo}:{comment.get('id')}",
                "repo": repo,
                "number": issue.get("number"),
                "author": (comment.get("user") or {}).get("login") or sender_login,
                "title": f"{repo}#{issue.get('number')}: {issue.get('title') or ''}",
                "body": str(comment.get("body") or ""),
                "created_at": comment.get("created_at"),
                "event_type": "github.issue_comment",
            },
        )

    if event_name in ("pull_request", "pull_request_review", "pull_request_review_comment"):
        pr = payload.get("pull_request") or {}
        review_or_comment = payload.get("review") or payload.get("comment") or {}
        body = str(review_or_comment.get("body") or pr.get("body") or "")
        ext_suffix = review_or_comment.get("id") or f"pr-{pr.get('number')}-{payload.get('action', 'opened')}"
        return ingest(
            db,
            user,
            source="github",
            payload={
                "id": f"gh:{repo}:{ext_suffix}",
                "repo": repo,
                "number": pr.get("number"),
                "author": (review_or_comment.get("user") or pr.get("user") or {}).get("login") or sender_login,
                "title": f"{repo}#{pr.get('number')}: {pr.get('title') or ''}",
                "body": body,
                "state": "merged" if pr.get("merged") else str(pr.get("state") or "open"),
                "html_url": pr.get("html_url"),
                "created_at": review_or_comment.get("submitted_at") or review_or_comment.get("created_at") or pr.get("updated_at"),
                "event_type": f"github.{event_name}",
            },
        )

    if event_name == "issues":
        issue = payload.get("issue") or {}
        return ingest(
            db,
            user,
            source="github",
            payload={
                "id": f"gh:{repo}:issue-{issue.get('number')}-{payload.get('action', 'opened')}",
                "repo": repo,
                "number": issue.get("number"),
                "author": (issue.get("user") or {}).get("login") or sender_login,
                "title": f"{repo}#{issue.get('number')}: {issue.get('title') or ''}",
                "body": str(issue.get("body") or ""),
                "created_at": issue.get("updated_at") or issue.get("created_at"),
                "event_type": "github.issues",
            },
        )

    return None, False


def reconcile_pr_decision_state(
    db: Session,
    user: User,
    *,
    action: Action,
    conversation_id: str | None = None,
) -> dict[str, Any]:
    """Sync NightOwl events, conversations, review tasks, memory, and audit after PR accept/reject."""
    payload = action.payload or {}
    result_detail = (action.result or {}).get("detail") or {}
    verified_payload = ((action.verification or {}).get("observed") or {}).get("payload") or {}

    repo = str(payload.get("repo") or result_detail.get("repo") or "").strip()
    issue_number = int(
        payload.get("issue_number")
        or payload.get("number")
        or result_detail.get("issue_number")
        or 0
    )
    if not repo or not issue_number:
        return {"updated": False}

    if action.kind == C.ACTION_APPROVE_PR:
        merged = bool(
            verified_payload.get("merged")
            if verified_payload.get("merged") is not None
            else (result_detail.get("merged") if result_detail.get("merged") is not None else payload.get("merge", True))
        )
        pr_state = "merged" if merged else "approved"
        verb = "accepted & merged" if merged else "approved"
    else:
        closed = bool(
            str(verified_payload.get("state") or result_detail.get("state") or "").lower() == "closed"
            or payload.get("close", True)
        )
        pr_state = "closed" if closed else "changes_requested"
        verb = "rejected & closed" if closed else "requested changes on"

    html_url = (
        verified_payload.get("html_url")
        or result_detail.get("html_url")
        or f"https://github.com/{repo}/pull/{issue_number}"
    )
    review_comment = str(payload.get("body") or "").strip()
    summary = f"PR {repo}#{issue_number} {verb}" + (
        f": {review_comment[:140]}" if review_comment else "."
    )

    now = datetime.now(timezone.utc)
    matched_event_ids: set[str] = set()
    for ev in db.scalars(
        select(Event).where(Event.user_id == user.id, Event.source == "github")
    ):
        ev_payload = dict(ev.payload or {})
        raw = dict(ev_payload.get("raw") or {})
        ev_repo = str(raw.get("repo") or "").strip()
        ev_num = raw.get("number") or raw.get("issue_number")
        if ev_repo == repo and ev_num is not None and int(ev_num) == issue_number:
            matched_event_ids.add(ev.id)
            raw["state"] = pr_state
            if html_url and not raw.get("html_url"):
                raw["html_url"] = html_url
            ev_payload["raw"] = raw
            ev.payload = ev_payload
            flag_modified(ev, "payload")
            if ev.processing_status in ("pending", "failed"):
                ev.processing_status = "processed"
                ev.processed_at = now

    thread_key = f"github:{repo}#{issue_number}"
    matched_conv_ids: set[str] = set()
    primary_conv_id: str | None = None
    msg_ext = f"gh:{repo}:pr:{issue_number}:{pr_state}:{action.id}"

    for conv in db.scalars(
        select(Conversation).where(Conversation.user_id == user.id)
    ):
        if (conversation_id and conv.id == conversation_id) or (
            thread_key in (conv.thread_keys or [])
        ):
            matched_conv_ids.add(conv.id)
            if primary_conv_id is None:
                primary_conv_id = conv.id
            conv.state = "resolved" if pr_state in ("merged", "closed") else "waiting"
            conv.open_question = None
            conv.summary = summary[:300]
            conv.last_activity_at = now
            if not db.scalar(
                select(Message).where(
                    Message.user_id == user.id,
                    Message.source == "github",
                    Message.external_id == msg_ext,
                )
            ):
                db.add(
                    Message(
                        user_id=user.id,
                        conversation_id=conv.id,
                        source="github",
                        external_id=msg_ext,
                        from_person_id=None,
                        direction="outbound",
                        subject=f"{repo}#{issue_number}",
                        body=summary,
                        sent_at=now,
                        intent="decision",
                        urgency="normal",
                        requires_response=False,
                        confidence=1.0,
                        entities={"repo": repo, "number": issue_number, "pr_state": pr_state},
                    )
                )

    closed_tasks = 0
    target_tag = f"{repo}#{issue_number}".lower()
    open_ids = matched_conv_ids | matched_event_ids
    for task in db.scalars(
        select(Task).where(
            Task.user_id == user.id,
            Task.status.in_((C.TASK_TODO, C.TASK_IN_PROGRESS, C.TASK_BLOCKED)),
        )
    ):
        if (task.source_id and task.source_id in open_ids) or (
            target_tag in (task.title or "").lower()
        ):
            task.status = C.TASK_DONE
            closed_tasks += 1

    db.add(
        Memory(
            user_id=user.id,
            layer=C.MEMORY_EPISODIC,
            kind="decision",
            subject=f"{repo}#{issue_number}",
            content=summary,
            confidence=0.95,
            status=C.MEMORY_CONFIRMED,
            source_kind="action",
            source_id=action.id,
            related_ids={
                "repo": repo,
                "issue_number": issue_number,
                "conversation_id": primary_conv_id,
            },
            tags=["github", "pull_request", pr_state],
        )
    )

    audit.record(
        db,
        user.id,
        C.AUDIT_EXECUTE,
        summary,
        detail={
            "repo": repo,
            "issue_number": issue_number,
            "state": pr_state,
            "action_id": action.id,
            "closed_tasks": closed_tasks,
        },
        action_id=action.id,
    )
    db.flush()
    return {
        "updated": True,
        "repo": repo,
        "number": issue_number,
        "state": pr_state,
        "html_url": html_url,
        "summary": summary,
        "closed_tasks": closed_tasks,
    }

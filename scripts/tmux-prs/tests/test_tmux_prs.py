"""Unit tests for tmux-prs (no live GitHub or fzf required)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from tmux_prs import cache, cli, github, models


class ModelsTests(unittest.TestCase):
    def test_format_relative_age(self) -> None:
        now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(models.format_relative_age("2026-12-16T11:59:30Z", now=now), "30s")
        self.assertEqual(models.format_relative_age("2026-12-16T11:45:00Z", now=now), "15m")
        self.assertEqual(models.format_relative_age("2026-12-16T09:00:00Z", now=now), "3h")
        self.assertEqual(models.format_relative_age("2026-12-14T12:00:00Z", now=now), "2d")
        self.assertEqual(models.format_relative_age("not-a-date", now=now), "")

    def test_fzf_line_round_trip(self) -> None:
        pr = models.PullRequest(
            repo="ddoghq/web-ui",
            number=59106,
            title="[CRED-3004] Gate CredentialMinter issuance",
            url="https://github.com/ddoghq/web-ui/pull/59106",
            is_draft=True,
            updated_at="2026-12-16T10:00:00Z",
            review_decision="APPROVED",
            ci_state="SUCCESS",
            account="tausif-rahman_ddog",
        )
        line = pr.to_fzf_line(now=datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc))
        self.assertEqual(models.PullRequest.url_from_fzf_line(line), pr.url)
        self.assertIn("[ddoghq/web-ui#59106]", line)
        self.assertIn("DRAFT", line)
        self.assertIn("✓CI", line)
        self.assertIn("✓Appr", line)
        self.assertIn("2h", line)

    def test_invalid_url_line_raises(self) -> None:
        with self.assertRaises(ValueError):
            models.PullRequest.url_from_fzf_line("not-a-url\trepo\t1\tdisp")


class GithubParsingTests(unittest.TestCase):
    def test_parse_gh_hosts_accounts_multi_user(self) -> None:
        hosts_yml = """
github.com:
    git_protocol: ssh
    users:
        tausman:
        tausif-rahman_ddog:
    user: tausif-rahman_ddog
"""
        self.assertEqual(
            github.parse_gh_hosts_accounts(hosts_yml),
            ["tausman", "tausif-rahman_ddog"],
        )

    def test_parse_gh_hosts_accounts_single_user_fallback(self) -> None:
        hosts_yml = """
github.com:
    user: tausman
    git_protocol: ssh
"""
        self.assertEqual(github.parse_gh_hosts_accounts(hosts_yml), ["tausman"])

    def test_parse_graphql_prs_handles_null_rollup(self) -> None:
        raw = json.dumps(
            {
                "data": {
                    "search": {
                        "nodes": [
                            {
                                "number": 57932,
                                "title": "Add SAT minting",
                                "url": "https://github.com/ddoghq/web-ui/pull/57932",
                                "isDraft": False,
                                "updatedAt": "2026-12-15T18:00:00Z",
                                "headRefName": "tausman/sat-mint",
                                "reviewDecision": "CHANGES_REQUESTED",
                                "repository": {"nameWithOwner": "ddoghq/web-ui"},
                                "commits": {
                                    "nodes": [{"commit": {"statusCheckRollup": {"state": "FAILURE"}}}]
                                },
                            },
                            {
                                "number": 374,
                                "title": "Bootstrap StackSets",
                                "url": "https://github.com/DataDog/cloudformation-template/pull/374",
                                "isDraft": True,
                                "updatedAt": "2026-12-14T12:00:00Z",
                                "headRefName": "tausman/stacksets",
                                "reviewDecision": None,
                                "repository": {"nameWithOwner": "DataDog/cloudformation-template"},
                                "commits": {"nodes": [{"commit": {"statusCheckRollup": None}}]},
                            },
                        ]
                    }
                }
            }
        )
        prs = github.parse_graphql_prs(raw, account="tausif-rahman_ddog")
        self.assertEqual(len(prs), 2)
        self.assertEqual(prs[0].ci_state, "FAILURE")
        self.assertEqual(prs[0].review_decision, "CHANGES_REQUESTED")
        self.assertEqual(prs[1].ci_state, "")
        self.assertEqual(prs[1].review_decision, "")

    def test_fetch_all_prs_deduplicates_and_sorts_by_updated_desc(self) -> None:
        older = models.PullRequest(
            repo="DataDog/repo",
            number=1,
            title="Older",
            url="https://github.com/DataDog/repo/pull/1",
            updated_at="2026-12-10T00:00:00Z",
        )
        newer = models.PullRequest(
            repo="ddoghq/web-ui",
            number=2,
            title="Newer",
            url="https://github.com/ddoghq/web-ui/pull/2",
            updated_at="2026-12-16T00:00:00Z",
        )

        def fake_fetch(acct: str, **_: object) -> list[models.PullRequest]:
            return [older, newer] if acct == "a" else [older]

        with mock.patch.object(github, "fetch_prs_for_account", side_effect=fake_fetch):
            prs = github.fetch_all_prs(accounts=["a", "b"], save_to_cache=False)

        self.assertEqual([p.url for p in prs], [newer.url, older.url])


class CacheTests(unittest.TestCase):
    def test_save_and_load_round_trip(self) -> None:
        pr = models.PullRequest(
            repo="ddoghq/web-ui",
            number=59106,
            title="Gate CredentialMinter",
            url="https://github.com/ddoghq/web-ui/pull/59106",
            is_draft=True,
            updated_at="2026-12-16T10:00:00Z",
            ci_state="SUCCESS",
            review_decision="APPROVED",
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "prs.json")
            cache.save_cache([pr], path=path)
            loaded = cache.load_cache(path=path)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded.prs, [pr])


class CliTests(unittest.TestCase):
    def test_parser_flags_work_before_or_after_subcommand(self) -> None:
        parser = cli.build_parser()
        before = parser.parse_args(["--review-requested", "-v", "list", "--cached"])
        after = parser.parse_args(["list", "--review-requested", "-v", "--cached"])
        self.assertTrue(before.review_requested)
        self.assertTrue(after.review_requested)
        self.assertTrue(before.verbose)
        self.assertTrue(after.verbose)
        self.assertTrue(before.cached)
        self.assertTrue(after.cached)


if __name__ == "__main__":
    unittest.main()

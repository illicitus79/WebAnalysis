#!/usr/bin/env python3
"""Website performance analyzer.

Given a URL, this tool fetches the page and a sample of linked resources,
then produces a performance-focused report and prioritized improvement plan.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
import time
from dataclasses import asdict, dataclass
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup


TEXT_EXTENSIONS = (
    ".css",
    ".js",
    ".mjs",
    ".json",
    ".xml",
    ".txt",
    ".svg",
)

STATIC_CACHE_EXTENSIONS = (
    ".css",
    ".js",
    ".mjs",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".avif",
    ".svg",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
)


@dataclass
class ResourceResult:
    url: str
    resource_type: str
    status_code: Optional[int]
    size_bytes: Optional[int]
    duration_ms: Optional[float]
    content_type: str
    content_encoding: str
    cache_control: str
    error: Optional[str] = None


@dataclass
class AnalysisResult:
    url: str
    final_url: str
    status_code: int
    ttfb_ms: float
    html_size_bytes: int
    request_count: int
    total_transfer_bytes: int
    render_blocking_scripts: int
    resources_sampled: int
    large_images: List[ResourceResult]
    uncompressed_text_resources: List[ResourceResult]
    weak_cache_resources: List[ResourceResult]
    slow_resources: List[ResourceResult]
    security_headers_missing: List[str]
    score: int
    score_breakdown: Dict[str, int]
    improvement_plan: List[Dict[str, str]]


class WebsiteAnalyzer:
    def __init__(self, timeout: int = 12, max_resources: int = 40, workers: int = 10):
        self.timeout = timeout
        self.max_resources = max_resources
        self.workers = workers
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (compatible; WebAnalyzer/1.0; "
                    "+https://example.local)"
                )
            }
        )

    def analyze(self, url: str) -> AnalysisResult:
        normalized = self._normalize_url(url)
        main_response, ttfb_ms = self._fetch_main(normalized)

        html = main_response.text
        html_size = len(main_response.content)
        parsed_url = main_response.url

        resource_links, render_blocking_scripts = self._extract_resources(html, parsed_url)
        sampled_resources = resource_links[: self.max_resources]
        resource_results = self._fetch_resources(sampled_resources)

        request_count = len(resource_links) + 1
        total_transfer = html_size + sum(r.size_bytes or 0 for r in resource_results)

        large_images = [
            r
            for r in resource_results
            if r.resource_type == "image" and (r.size_bytes or 0) > 300 * 1024
        ]

        uncompressed_text = [
            r
            for r in resource_results
            if self._is_text_resource(r) and not self._is_compressed(r)
        ]

        weak_cache = [
            r
            for r in resource_results
            if self._is_likely_static(r.url) and not self._has_strong_cache(r.cache_control)
        ]

        slow_resources = [r for r in resource_results if (r.duration_ms or 0) > 1000]

        missing_security_headers = self._missing_security_headers(main_response.headers)

        score, breakdown = self._calculate_score(
            ttfb_ms=ttfb_ms,
            html_size=html_size,
            request_count=request_count,
            total_transfer=total_transfer,
            render_blocking_scripts=render_blocking_scripts,
            large_images=len(large_images),
            uncompressed_text=len(uncompressed_text),
            weak_cache=len(weak_cache),
        )

        plan = self._build_improvement_plan(
            ttfb_ms=ttfb_ms,
            request_count=request_count,
            total_transfer=total_transfer,
            render_blocking_scripts=render_blocking_scripts,
            large_images=large_images,
            uncompressed_text=uncompressed_text,
            weak_cache=weak_cache,
            slow_resources=slow_resources,
        )

        return AnalysisResult(
            url=normalized,
            final_url=parsed_url,
            status_code=main_response.status_code,
            ttfb_ms=ttfb_ms,
            html_size_bytes=html_size,
            request_count=request_count,
            total_transfer_bytes=total_transfer,
            render_blocking_scripts=render_blocking_scripts,
            resources_sampled=len(resource_results),
            large_images=large_images[:10],
            uncompressed_text_resources=uncompressed_text[:10],
            weak_cache_resources=weak_cache[:10],
            slow_resources=slow_resources[:10],
            security_headers_missing=missing_security_headers,
            score=score,
            score_breakdown=breakdown,
            improvement_plan=plan,
        )

    def _normalize_url(self, url: str) -> str:
        if not urlparse(url).scheme:
            return f"https://{url.strip()}"
        return url.strip()

    def _fetch_main(self, url: str) -> Tuple[requests.Response, float]:
        start = time.perf_counter()
        response = self.session.get(url, timeout=self.timeout, allow_redirects=True)
        duration_ms = (time.perf_counter() - start) * 1000
        response.raise_for_status()

        # response.elapsed is closest to TTFB in requests; fallback to total duration.
        ttfb = response.elapsed.total_seconds() * 1000 if response.elapsed else duration_ms
        return response, ttfb

    def _extract_resources(self, html: str, base_url: str) -> Tuple[List[Tuple[str, str]], int]:
        soup = BeautifulSoup(html, "html.parser")
        resources: List[Tuple[str, str]] = []
        seen = set()

        def add_link(href: Optional[str], rtype: str) -> None:
            if not href:
                return
            href = href.strip()
            if href.startswith(("data:", "javascript:", "mailto:", "tel:")):
                return
            abs_url = urljoin(base_url, href)
            if abs_url in seen:
                return
            seen.add(abs_url)
            resources.append((abs_url, rtype))

        for link in soup.find_all("link"):
            rel = " ".join(link.get("rel", [])).lower()
            href = link.get("href")
            if "stylesheet" in rel or href:
                add_link(href, "stylesheet" if "stylesheet" in rel else "link")

        for script in soup.find_all("script"):
            src = script.get("src")
            if src:
                add_link(src, "script")

        for img in soup.find_all("img"):
            add_link(img.get("src"), "image")

        for source in soup.find_all("source"):
            srcset = source.get("srcset")
            if srcset:
                first_candidate = srcset.split(",")[0].strip().split(" ")[0]
                add_link(first_candidate, "media")

        render_blocking_scripts = 0
        head = soup.head
        if head:
            for script in head.find_all("script"):
                if script.get("src") and not script.get("async") and not script.get("defer"):
                    render_blocking_scripts += 1

        return resources, render_blocking_scripts

    def _fetch_resources(self, resources: Sequence[Tuple[str, str]]) -> List[ResourceResult]:
        if not resources:
            return []

        with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as pool:
            futures = [pool.submit(self._probe_resource, url, rtype) for url, rtype in resources]
            return [f.result() for f in concurrent.futures.as_completed(futures)]

    def _probe_resource(self, url: str, resource_type: str) -> ResourceResult:
        start = time.perf_counter()
        try:
            response = self.session.get(url, timeout=self.timeout, stream=True)
            size = self._infer_content_length(response)

            if size is None:
                sampled = 0
                limit = 2 * 1024 * 1024
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        break
                    sampled += len(chunk)
                    if sampled >= limit:
                        break
                size = sampled

            duration_ms = (time.perf_counter() - start) * 1000
            return ResourceResult(
                url=url,
                resource_type=resource_type,
                status_code=response.status_code,
                size_bytes=size,
                duration_ms=duration_ms,
                content_type=response.headers.get("content-type", ""),
                content_encoding=response.headers.get("content-encoding", ""),
                cache_control=response.headers.get("cache-control", ""),
            )
        except requests.RequestException as exc:
            duration_ms = (time.perf_counter() - start) * 1000
            return ResourceResult(
                url=url,
                resource_type=resource_type,
                status_code=None,
                size_bytes=None,
                duration_ms=duration_ms,
                content_type="",
                content_encoding="",
                cache_control="",
                error=str(exc),
            )

    @staticmethod
    def _infer_content_length(response: requests.Response) -> Optional[int]:
        value = response.headers.get("content-length")
        if not value:
            return None
        try:
            return int(value)
        except ValueError:
            return None

    @staticmethod
    def _is_text_resource(resource: ResourceResult) -> bool:
        ctype = resource.content_type.lower()
        if any(t in ctype for t in ("text/", "javascript", "json", "xml", "svg")):
            return True
        path = urlparse(resource.url).path.lower()
        return path.endswith(TEXT_EXTENSIONS)

    @staticmethod
    def _is_compressed(resource: ResourceResult) -> bool:
        encoding = resource.content_encoding.lower()
        return any(enc in encoding for enc in ("gzip", "br", "zstd", "deflate"))

    @staticmethod
    def _is_likely_static(url: str) -> bool:
        path = urlparse(url).path.lower()
        return path.endswith(STATIC_CACHE_EXTENSIONS)

    @staticmethod
    def _has_strong_cache(cache_control: str) -> bool:
        cc = cache_control.lower()
        if "no-store" in cc or "no-cache" in cc:
            return False
        if "immutable" in cc:
            return True
        if "max-age" in cc:
            try:
                parts = [part.strip() for part in cc.split(",")]
                for part in parts:
                    if part.startswith("max-age"):
                        max_age = int(part.split("=")[1])
                        return max_age >= 86400
            except (ValueError, IndexError):
                return False
        return False

    @staticmethod
    def _missing_security_headers(headers: requests.structures.CaseInsensitiveDict) -> List[str]:
        required = [
            "Strict-Transport-Security",
            "Content-Security-Policy",
            "X-Content-Type-Options",
            "Referrer-Policy",
        ]
        return [h for h in required if h not in headers]

    def _calculate_score(
        self,
        *,
        ttfb_ms: float,
        html_size: int,
        request_count: int,
        total_transfer: int,
        render_blocking_scripts: int,
        large_images: int,
        uncompressed_text: int,
        weak_cache: int,
    ) -> Tuple[int, Dict[str, int]]:
        score = 100
        breakdown: Dict[str, int] = {}

        def penalize(label: str, points: int) -> None:
            nonlocal score
            if points <= 0:
                return
            score -= points
            breakdown[label] = -points

        if ttfb_ms > 1800:
            penalize("slow_server_response", 20)
        elif ttfb_ms > 800:
            penalize("moderate_server_response", 10)

        if html_size > 500 * 1024:
            penalize("large_html", 20)
        elif html_size > 200 * 1024:
            penalize("medium_html", 10)

        if request_count > 150:
            penalize("too_many_requests", 20)
        elif request_count > 80:
            penalize("many_requests", 10)

        if total_transfer > 6 * 1024 * 1024:
            penalize("very_heavy_page", 20)
        elif total_transfer > 3 * 1024 * 1024:
            penalize("heavy_page", 10)

        penalize("render_blocking_scripts", min(20, render_blocking_scripts * 3))
        penalize("oversized_images", min(20, large_images * 2))
        penalize("uncompressed_text_assets", min(15, uncompressed_text * 2))
        penalize("weak_static_caching", min(10, weak_cache))

        score = max(0, min(100, score))
        return score, breakdown

    def _build_improvement_plan(
        self,
        *,
        ttfb_ms: float,
        request_count: int,
        total_transfer: int,
        render_blocking_scripts: int,
        large_images: List[ResourceResult],
        uncompressed_text: List[ResourceResult],
        weak_cache: List[ResourceResult],
        slow_resources: List[ResourceResult],
    ) -> List[Dict[str, str]]:
        plan: List[Dict[str, str]] = []

        if ttfb_ms > 800:
            plan.append(
                {
                    "priority": "High",
                    "problem": f"High server response time (TTFB {ttfb_ms:.0f} ms)",
                    "action": (
                        "Enable server-side caching, optimize backend/database hot paths, "
                        "and serve through a CDN edge close to users."
                    ),
                    "expected_impact": "Faster first render and improved Core Web Vitals.",
                }
            )

        if render_blocking_scripts > 0:
            plan.append(
                {
                    "priority": "High",
                    "problem": f"{render_blocking_scripts} render-blocking scripts in <head>",
                    "action": (
                        "Add defer/async to non-critical scripts, inline critical CSS, "
                        "and move non-essential JS after first paint."
                    ),
                    "expected_impact": "Shorter render path and faster LCP/FCP.",
                }
            )

        if total_transfer > 3 * 1024 * 1024:
            plan.append(
                {
                    "priority": "High",
                    "problem": f"Heavy page transfer size ({total_transfer / (1024 * 1024):.2f} MB)",
                    "action": (
                        "Reduce JavaScript bundle size (tree-shaking/code splitting), optimize media, "
                        "and remove unused third-party dependencies."
                    ),
                    "expected_impact": "Lower download/parse time and better mobile performance.",
                }
            )

        if large_images:
            plan.append(
                {
                    "priority": "Medium",
                    "problem": f"{len(large_images)} oversized images (>300 KB)",
                    "action": (
                        "Convert images to AVIF/WebP, resize to displayed dimensions, and use responsive srcset."
                    ),
                    "expected_impact": "Smaller payload and faster visual completion.",
                }
            )

        if uncompressed_text:
            plan.append(
                {
                    "priority": "Medium",
                    "problem": f"{len(uncompressed_text)} text assets appear uncompressed",
                    "action": "Enable Brotli/Gzip compression for HTML, CSS, JS, JSON, and SVG.",
                    "expected_impact": "Substantially lower transfer size for text resources.",
                }
            )

        if weak_cache:
            plan.append(
                {
                    "priority": "Medium",
                    "problem": f"{len(weak_cache)} static assets have weak/no cache policy",
                    "action": (
                        "Set long-lived cache headers (cache-control: public, max-age=31536000, immutable) "
                        "for versioned static files."
                    ),
                    "expected_impact": "Faster repeat visits and reduced origin load.",
                }
            )

        if request_count > 80:
            plan.append(
                {
                    "priority": "Low",
                    "problem": f"High number of requests ({request_count})",
                    "action": "Consolidate assets, lazy-load below-the-fold resources, and preconnect to critical origins.",
                    "expected_impact": "Lower connection overhead and improved loading stability.",
                }
            )

        if slow_resources:
            top_slow = sorted(slow_resources, key=lambda r: r.duration_ms or 0, reverse=True)[:3]
            slow_targets = ", ".join(urlparse(r.url).netloc for r in top_slow if r.url)
            if slow_targets:
                plan.append(
                    {
                        "priority": "Low",
                        "problem": "Some resources are consistently slow to fetch",
                        "action": f"Audit and optimize slow origins: {slow_targets}.",
                        "expected_impact": "Reduced tail latency during page load.",
                    }
                )

        if not plan:
            plan.append(
                {
                    "priority": "Low",
                    "problem": "No major bottlenecks detected in the sampled resource set",
                    "action": "Validate with Lighthouse/WebPageTest for lab metrics and CrUX for real-user metrics.",
                    "expected_impact": "Higher confidence and continuous performance governance.",
                }
            )

        return plan


def bytes_to_human(value: int) -> str:
    units = ["B", "KB", "MB", "GB"]
    size = float(value)
    for unit in units:
        if size < 1024 or unit == units[-1]:
            return f"{size:.2f} {unit}"
        size /= 1024
    return f"{size:.2f} GB"


def print_report(result: AnalysisResult) -> None:
    print("=" * 72)
    print("Website Performance Analysis")
    print("=" * 72)
    print(f"Input URL: {result.url}")
    print(f"Final URL: {result.final_url}")
    print(f"HTTP Status: {result.status_code}")
    print(f"Performance Score: {result.score}/100")
    print()

    print("Key Metrics")
    print("-" * 72)
    print(f"TTFB: {result.ttfb_ms:.0f} ms")
    print(f"HTML Size: {bytes_to_human(result.html_size_bytes)}")
    print(f"Requests (estimated): {result.request_count}")
    print(f"Transfer Size (sampled): {bytes_to_human(result.total_transfer_bytes)}")
    print(f"Render-blocking scripts: {result.render_blocking_scripts}")
    print(f"Resources sampled: {result.resources_sampled}")
    print()

    if result.score_breakdown:
        print("Score Penalties")
        print("-" * 72)
        for key, value in sorted(result.score_breakdown.items()):
            print(f"{key}: {value}")
        print()

    print("Improvement Plan")
    print("-" * 72)
    for idx, item in enumerate(result.improvement_plan, start=1):
        print(f"{idx}. [{item['priority']}] {item['problem']}")
        print(f"   Action: {item['action']}")
        print(f"   Impact: {item['expected_impact']}")
    print()

    if result.large_images:
        print("Top Oversized Images")
        print("-" * 72)
        for res in result.large_images[:5]:
            print(f"- {res.url} ({bytes_to_human(res.size_bytes or 0)})")
        print()

    if result.uncompressed_text_resources:
        print("Top Uncompressed Text Assets")
        print("-" * 72)
        for res in result.uncompressed_text_resources[:5]:
            print(f"- {res.url}")
        print()

    if result.weak_cache_resources:
        print("Top Weak-Cache Static Assets")
        print("-" * 72)
        for res in result.weak_cache_resources[:5]:
            cc = res.cache_control or "(missing)"
            print(f"- {res.url} | cache-control: {cc}")
        print()

    if result.security_headers_missing:
        print("Security Headers Missing")
        print("-" * 72)
        print(", ".join(result.security_headers_missing))
        print()

    print("Note: This tool uses heuristic scoring based on sampled resources. "
          "For CWV lab/field metrics, combine with Lighthouse and CrUX data.")


def result_to_json_dict(result: AnalysisResult) -> Dict[str, object]:
    data = asdict(result)
    return data


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Analyze website performance and suggest improvements.")
    parser.add_argument("url", help="Website URL to analyze (e.g., https://example.com)")
    parser.add_argument("--timeout", type=int, default=12, help="HTTP request timeout in seconds")
    parser.add_argument("--max-resources", type=int, default=40, help="Max linked resources to sample")
    parser.add_argument("--workers", type=int, default=10, help="Parallel workers for resource probing")
    parser.add_argument("--json-out", help="Write full analysis as JSON to this file")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    analyzer = WebsiteAnalyzer(
        timeout=args.timeout,
        max_resources=max(1, args.max_resources),
        workers=max(1, args.workers),
    )

    try:
        result = analyzer.analyze(args.url)
    except requests.RequestException as exc:
        print(f"Failed to analyze URL: {exc}", file=sys.stderr)
        return 2

    print_report(result)

    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump(result_to_json_dict(result), f, indent=2)
        print(f"JSON report written to: {args.json_out}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

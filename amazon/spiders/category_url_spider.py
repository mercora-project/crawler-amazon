import logging
from typing import Any, Dict, List, Optional
import scrapy

from amazon.items import DiscoveredUrlItem
from amazon.parsers import (
    build_browse_node_search_url,
    extract_browse_node_id,
    parse_child_browse_nodes,
    parse_search_next_page,
    parse_search_results_page,
)

logger = logging.getLogger("AmazonCategoryUrlSpider")


def _parse_bool(val: Optional[str]) -> Optional[bool]:
    if val is None:
        return None
    return str(val).lower() in ("true", "1", "yes")


class CategoryUrlSpider(scrapy.Spider):
    name = "category_urls"
    allowed_domains = ["amazon.ae"]

    def __init__(
        self,
        countries: Optional[str] = None,
        categories: Optional[str] = None,
        nodes: Optional[str] = None,
        urls: Optional[str] = None,
        max_pages: Optional[str] = None,
        subcategories: Optional[str] = None,
        max_depth: Optional[str] = None,
        sorts: Optional[str] = None,
        save_to_redis: Optional[str] = None,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self._countries_arg = countries
        self._categories_arg = categories
        self._nodes_arg = [n.strip() for n in nodes.split(",") if n.strip()] if nodes else []
        self._urls_arg = [u.strip() for u in urls.split(",") if u.strip()] if urls else []
        self._max_pages_arg = int(max_pages) if max_pages is not None else None
        self._subcategories_arg = _parse_bool(subcategories)
        self._max_depth_arg = int(max_depth) if max_depth is not None else None
        self._sorts_list: List[Optional[str]] = (
            [s.strip() for s in sorts.split(",") if s.strip()] if sorts else [None]
        )
        self.save_to_redis = _parse_bool(save_to_redis)

        self.max_pages = 20
        self.max_consecutive_empty_pages = 2
        self.crawl_subcategories = True
        self.max_depth = 2

        self.target_countries: List[Dict[str, Any]] = []
        self.target_categories: List[Dict[str, Any]] = []
        self.discovered_keys = set()
        self.visited_nodes = set()
        self.total_discovered = 0

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        spider = super().from_crawler(crawler, *args, **kwargs)
        spider._init_from_settings(crawler.settings)
        return spider

    def _init_from_settings(self, settings) -> None:
        self.max_pages = (
            self._max_pages_arg
            if self._max_pages_arg is not None
            else settings.getint("MAX_PAGES_PER_CATEGORY", 20)
        )
        self.max_consecutive_empty_pages = settings.getint("MAX_CONSECUTIVE_EMPTY_PAGES", 2)
        self.crawl_subcategories = (
            self._subcategories_arg
            if self._subcategories_arg is not None
            else settings.getbool("CRAWL_SUBCATEGORIES", True)
        )
        self.max_depth = (
            self._max_depth_arg
            if self._max_depth_arg is not None
            else settings.getint("MAX_SUBCATEGORY_DEPTH", 2)
        )

        countries_map = settings.getdict("COUNTRIES")
        default_codes = settings.getlist("DEFAULT_COUNTRIES") or list(countries_map.keys())
        selected_codes = (
            [c.strip() for c in self._countries_arg.split(",") if c.strip()]
            if self._countries_arg
            else default_codes
        )
        self.target_countries = [
            countries_map[code] for code in selected_codes if code in countries_map
        ]

        if self._nodes_arg or self._urls_arg:
            direct_categories: List[Dict[str, Any]] = []
            seen_ids = set()
            for raw_node in self._nodes_arg:
                nid = extract_browse_node_id(raw_node)
                if nid and nid not in seen_ids:
                    seen_ids.add(nid)
                    direct_categories.append({"id": f"node_{nid}", "name": f"Node {nid}", "node_id": nid})
            for raw_url in self._urls_arg:
                nid = extract_browse_node_id(raw_url)
                if nid and nid not in seen_ids:
                    seen_ids.add(nid)
                    direct_categories.append({"id": f"node_{nid}", "name": f"Node {nid}", "node_id": nid})
                elif not nid:
                    self.logger.warning("Could not extract browse node ID from URL: %s", raw_url)
            self.target_categories = direct_categories
        else:
            categories_map = settings.getdict("CATEGORIES")
            if self._categories_arg:
                selected_cats = [c.strip() for c in self._categories_arg.split(",") if c.strip()]
                self.target_categories = [
                    categories_map[cid] for cid in selected_cats if cid in categories_map
                ]
            else:
                self.target_categories = list(categories_map.values())

    def _make_search_request(
        self,
        country: Dict[str, Any],
        category: Dict[str, Any],
        node_id: str,
        page: int = 1,
        depth: int = 0,
        ancestors: Optional[set] = None,
        sort: Optional[str] = None,
        consecutive_zero_new: int = 0,
        referer: Optional[str] = None,
    ) -> scrapy.Request:
        domain = country.get("domain", "www.amazon.ae")
        url = build_browse_node_search_url(node_id=node_id, page=page, domain=domain, sort=sort)
        meta: Dict[str, Any] = {
            "country": country,
            "category": category,
            "node_id": node_id,
            "page": page,
            "depth": depth,
            "ancestors": set(ancestors or set()),
            "sort": sort,
            "consecutive_zero_new": consecutive_zero_new,
        }
        if referer:
            meta["referer"] = referer

        return scrapy.Request(
            url=url,
            callback=self.parse_search_page,
            errback=self.handle_request_error,
            dont_filter=True,
            meta=meta,
        )

    async def start(self):
        self.logger.info(
            "CategoryUrlSpider started | Countries: %s | Categories: %s | MaxPages: %d",
            [c["code"] for c in self.target_countries],
            [c["id"] for c in self.target_categories],
            self.max_pages,
        )

        for country in self.target_countries:
            c_code = country["code"]
            for cat in self.target_categories:
                node_id = str(cat.get("node_id") or "").strip()
                if not node_id:
                    continue
                for sort in self._sorts_list:
                    visit_key = (c_code, node_id, sort)
                    if visit_key in self.visited_nodes:
                        continue
                    self.visited_nodes.add(visit_key)
                    yield self._make_search_request(
                        country=country,
                        category=cat,
                        node_id=node_id,
                        page=1,
                        depth=0,
                        ancestors=set(),
                        sort=sort,
                    )

    def parse_search_page(self, response):
        country = response.meta["country"]
        category = response.meta["category"]
        node_id = response.meta["node_id"]
        page = response.meta["page"]
        depth = response.meta["depth"]
        ancestors = response.meta["ancestors"]
        sort = response.meta.get("sort")
        consecutive_zero_new = response.meta["consecutive_zero_new"]

        c_code = country["code"]
        domain = country.get("domain", "www.amazon.ae")

        raw_items = parse_search_results_page(response.text, country=country, category=category)
        new_items_count = 0

        for raw in raw_items:
            dedup_key = f"{c_code}:{raw['sku']}"
            if dedup_key not in self.discovered_keys:
                self.discovered_keys.add(dedup_key)
                new_items_count += 1
                self.total_discovered += 1
                yield DiscoveredUrlItem(
                    sku=raw["sku"],
                    url=raw["url"],
                    title=raw.get("title"),
                    brand=raw.get("brand"),
                    price=raw.get("price"),
                    sale_price=raw.get("sale_price"),
                    is_buyable=raw.get("is_buyable", True),
                    category_id=raw["category_id"],
                    category_name=raw["category_name"],
                    country_code=raw["country_code"],
                    country_prefix=raw["country_prefix"],
                    currency=raw["currency"],
                    store_id=raw.get("store_id"),
                    discovered_at_utc=raw["discovered_at_utc"],
                )

        self.logger.info(
            "[%s] [%s] Node %s Page %d/%d -> %d items (%d new, total: %d)",
            c_code.upper(),
            category["id"],
            node_id,
            page,
            self.max_pages,
            len(raw_items),
            new_items_count,
            self.total_discovered,
        )

        if page == 1 and self.crawl_subcategories and depth < self.max_depth:
            children = parse_child_browse_nodes(
                response.text,
                current_node_id=node_id,
                ancestor_node_ids=ancestors,
            )
            next_ancestors = ancestors | {node_id}
            for child in children:
                child_id = child["node_id"]
                visit_key = (c_code, child_id, sort)
                if visit_key in self.visited_nodes:
                    continue
                self.visited_nodes.add(visit_key)
                child_cat = {
                    "id": f"{category['id']}:{child_id}",
                    "name": f"{category['name']} > {child['name']}",
                    "node_id": child_id,
                }
                yield self._make_search_request(
                    country=country,
                    category=child_cat,
                    node_id=child_id,
                    page=1,
                    depth=depth + 1,
                    ancestors=next_ancestors,
                    sort=sort,
                    referer=response.url,
                )

        if not raw_items or page >= self.max_pages:
            return

        if new_items_count == 0:
            consecutive_zero_new += 1
            if consecutive_zero_new >= self.max_consecutive_empty_pages:
                self.logger.info(
                    "[%s] [%s] Stopping node %s after %d consecutive pages with 0 new items.",
                    c_code.upper(),
                    category["id"],
                    node_id,
                    consecutive_zero_new,
                )
                return
        else:
            consecutive_zero_new = 0

        next_url = parse_search_next_page(response.text, domain=domain)
        if not next_url:
            return

        yield self._make_search_request(
            country=country,
            category=category,
            node_id=node_id,
            page=page + 1,
            depth=depth,
            ancestors=ancestors,
            sort=sort,
            consecutive_zero_new=consecutive_zero_new,
            referer=response.url,
        )

    def handle_request_error(self, failure):
        node_id = failure.request.meta.get("node_id", "UNKNOWN")
        self.logger.error("Search request failed for node %s: %s", node_id, failure.value)

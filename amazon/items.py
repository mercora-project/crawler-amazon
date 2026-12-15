from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


def iso_utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class DiscoveredUrlItem:
    sku: str
    url: str
    title: Optional[str] = None
    brand: Optional[str] = None
    price: Optional[float] = None
    sale_price: Optional[float] = None
    is_buyable: bool = True
    category_id: str = ""
    category_name: str = ""
    country_code: str = "ae"
    currency: str = "AED"
    store_id: Optional[str] = None
    discovered_at_utc: str = field(default_factory=iso_utc_now)


@dataclass
class ProductItem:
    sku: str
    url: str
    title: str
    brand: Optional[str] = None
    price: Optional[float] = None
    sale_price: Optional[float] = None
    currency: str = "AED"
    is_buyable: bool = True
    availability: Optional[str] = None
    seller_name: Optional[str] = None
    category_id: str = ""
    category_name: str = ""
    country_code: str = "ae"
    store_id: Optional[str] = None
    mpn: Optional[str] = None
    model_number: Optional[str] = None
    ean: Optional[str] = None
    images: List[str] = field(default_factory=list)
    specs: Dict[str, Any] = field(default_factory=dict)
    variant_dimensions: Dict[str, Any] = field(default_factory=dict)
    scraped_at_utc: str = field(default_factory=iso_utc_now)

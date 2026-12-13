import ipaddress
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field


ALLOWED_DOMAINS = [
    "localhost",
    "127.0.0.1",
    "staging.example.com",
    "www.saucedemo.com",
    "practicetestautomation.com",
    "demowebshop.tricentis.com",
]

MCP_SERVER_COMMAND = [
    "npx",
    "-y",
    "@angiejones/mcp-selenium@0.2.3",
]

TIMEOUT_DEFAULTS = {
    "browser_start_seconds": 30,
    "page_load_seconds": 30,
    "locator_seconds": 10,
    "assertion_seconds": 10,
}


class TrustedSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allowed_domains: list[str]
    mcp_server_command: list[str]
    timeout_defaults: dict[str, int]

    @property
    def allowed_domain_set(self) -> set[str]:
        return set(self.allowed_domains)

    def is_url_allowed(self, url: str) -> bool:
        host = urlparse(url).hostname
        if host is None:
            return False
        return host.lower() in self.allowed_domain_set


def load_settings() -> TrustedSettings:
    settings = TrustedSettings(
        allowed_domains=ALLOWED_DOMAINS,
        mcp_server_command=MCP_SERVER_COMMAND,
        timeout_defaults=TIMEOUT_DEFAULTS,
    )
    for domain in settings.allowed_domains:
        if "://" in domain or "/" in domain:
            raise ValueError("allowed_domains must contain hostnames only")
        try:
            ipaddress.ip_address(domain)
        except ValueError:
            if not domain or any(char.isspace() for char in domain):
                raise ValueError("allowed_domains must contain valid hostnames")
    return settings

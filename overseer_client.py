"""HTTP client for the Overseer. Only the Depot uses this module."""

OVERSEER_BASE_URL = "http://172.30.0.1:8000"
HEALTH_URL = OVERSEER_BASE_URL + "/health"
ADJUDICATE_URL = OVERSEER_BASE_URL + "/adjudicate"

# TODO (feature/overseer-client): ask for a verdict, with timeouts, retries and Retry-After

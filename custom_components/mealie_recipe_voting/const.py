"""Constants for Mealie Recipe Voting."""

DOMAIN = "mealie_recipe_voting"
NAME = "Mealie Recipe Voting"

CONF_MEALIE_ENTRY_ID = "mealie_config_entry_id"
CONF_HERMES_URL = "hermes_url"
CONF_HERMES_API_KEY = "hermes_api_key"
CONF_HERMES_MODEL = "hermes_model"
CONF_PLAN_TIME = "planning_time"
CONF_VOTE_HOURS = "vote_hours"
CONF_LEAD_DAYS = "lead_days"
CONF_FAMILY_RULES = "family_rules"
CONF_BLOCKED_INGREDIENTS = "blocked_ingredients"
CONF_NOTIFY_SERVICES = "notify_services"

DEFAULT_HERMES_MODEL = "hermes-agent"
DEFAULT_PLAN_TIME = "09:00"
DEFAULT_VOTE_HOURS = 24
DEFAULT_LEAD_DAYS = 5
MIN_LEAD_DAYS = 1
MAX_LEAD_DAYS = 30
RECIPE_PAGE_SIZE = 100
MAX_RECIPE_PAGES = 50
MAX_HERMES_CANDIDATES = 25
MAX_RECENT_DAYS = 28
NOTIFICATION_ACTION_PREFIX = "MEALIE_REJECT_"
STORAGE_VERSION = 1

# Architecture and implementation plan

## Goal

A Marketplace-installierbare Home Assistant integration plans a dinner in Mealie for a configurable lead time (default five days), asks Hermes to choose a family-suitable existing Mealie recipe, and sends an actionable notification to every Home Assistant Companion App device. Any one "Dagegen" vote vetoes that proposal and immediately starts a new 24-hour round. No veto before the deadline accepts the current recipe.

## Delivery format

A bare Home Assistant YAML package is not installable through the Marketplace. This draft is therefore a HACS/Marketplace custom integration (`custom_components/mealie_recipe_voting`) with `hacs.json`, a config flow, and a single integration per repository. It can be added as a custom Marketplace repository after publication; default-catalog submission is separate.

## Component boundaries

- Use the existing Home Assistant Mealie integration's `mealie.get_recipes`, `mealie.get_recipe`, `mealie.get_mealplan`, `mealie.set_mealplan`, `mealie.update_mealplan`, and `mealie.delete_mealplan` actions. For compatibility with the supported HA service schema, `mealie.get_recipes` is called with `config_entry_id` and `result_limit` (maximum 100), without `page`. Use the recipe's UUID `id` for `set_mealplan`; Mealie can reject a slug there. Do not store a second Mealie token.
- Send a bounded list of recipe IDs, names, ingredients, metadata, recent meal names, and vetoed IDs to Hermes' OpenAI-compatible `/v1/chat/completions` endpoint. Hermes returns only a JSON selection; Home Assistant validates that the selected ID was in the candidate list.
- Store per-date workflow state in Home Assistant's `.storage` via `Store`; keep proposal/action IDs unique so stale notification buttons are ignored.
- Expose a per-config-entry `button` entity for an unscheduled run. It targets today plus the current options lead time and calls the same guarded workflow as the scheduled tick; active rounds and existing Mealie dinners are not duplicated or overwritten.
- Show per-device `notify.mobile_app_*` actions in a multi-select dropdown, preselected by default and labeled with matching `notify.*` entities when available. Continue calling the legacy per-device actions because `notify.send_message` for entities only supports title/message and cannot carry the actionable voting payload. Use `mobile_app_notification_action` events; one veto is sufficient, and each proposal gets its own 24-hour deadline.
- Never overwrite a pre-existing dinner entry. Before every update, re-read the tracked mealplan ID and require it still to contain the expected recipe. If a person changed or removed it, stop and alert rather than overwrite. If all candidates have been rejected, replace the unchanged automated recipe entry with a note and alert the household.

## Configuration

Config flow selects an existing Mealie config entry and stores a Hermes API URL/key. Options configure the local planning time (default 09:00), an editable lead time (default five days; 1–30), 24-hour voting window, prompt-level household rules, hard-blocked ingredient terms, and optional notification-service override.

## Build and verification sequence

1. Add pure selection/prompt parsing tests; run them red, then implement the helpers and verify green.
2. Implement the Home Assistant config flow, persistent workflow manager, Mealie calls, Hermes client, and notification event handling.
3. Add manifest/HACS metadata, translations, German setup documentation, and CI validation.
4. Run unit tests, Python compilation, JSON/YAML parsing, static security checks, and an independent code review.
5. Publish through the approved public GitHub repository; default-catalog submission to `hacs/default` is a separate step.

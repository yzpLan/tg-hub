#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
image="${1:-tg-hub:1.1.9}"
for t in ai_profiles_smoke ai_bot_history_smoke archive_query_perf_smoke ai_web_history_smoke navigation_read_smoke permission_migration_smoke standing_send_smoke ai_smoke ai_provider_smoke ai_summary_smoke ai_highlights_smoke ai_route_usage_smoke ai_model_workflow_smoke ai_context_reply_smoke ai_mutation_security_smoke ai_public_web_smoke bot_menu_smoke ai_approval_smoke mcp_smoke mcp_archive_pagination_smoke mcp_rate_smoke private_send_smoke mcp_tools_smoke telegram_recent_smoke archive_writeback_smoke source_add_enabled_smoke telethon_session_smoke archive_health_cadence_smoke archive_mutation_smoke retention_defaults_smoke quiet_archive_smoke ordinary_batch_smoke archive_append_smoke manual_projection_smoke io_optimization_smoke auth_smoke auth_security_smoke multi_smoke archive_smoke name_sync_smoke dialog_cache_smoke local_cleanup_activity_smoke automation_actual_test_smoke credential_backup_smoke archive_diagnostics_smoke automation_batch_smoke ui_contract_smoke archive_lists_smoke log_maintenance_smoke log_live_smoke automation_smoke download_queue_smoke telegram_download_security_smoke unified_download_smoke link_download_smoke download_logs_smoke smoke; do
  echo "=== $t"
  set --
  case "$t" in auth_smoke|auth_security_smoke) ;; *) set -- -e TG_HUB_ADMIN_PASSWORD=qa-test-admin;; esac
  docker run --rm --network none "$@" -e PYTHONPATH=/opt/tg-hub -e TG_HUB_DATA=/tmp/data -e TG_HUB_ARCHIVES=/tmp/legacy-archives -e TG_HUB_DOWNLOADS=/tmp/downloads -v "$PWD/tests:/opt/tg-hub/tests:ro" "$image" python "tests/$t.py"
done

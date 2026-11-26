resource "grafana_dashboard" "falco" {
  config_json = file("${path.module}/falco-dashboard.json")
}

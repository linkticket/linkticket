resource "grafana_dashboard" "falco" {
  config_json = file("${path.module}/falco-dashboard.json")
}

resource "grafana_dashboard" "loki" {
  config_json = file("${path.module}/loki-dashboard.json")
}
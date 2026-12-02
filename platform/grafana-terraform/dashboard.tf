resource "grafana_dashboard" "falco" {
  config_json = file("${path.module}/falco-dashboard.json")
}

resource "grafana_dashboard" "loki" {
  config_json = file("${path.module}/loki-dashboard.json")
}
resource "grafana_dashboard" "linkticket_app" {
  config_json = file("${path.module}/linkticket-app-dashboard.json")
}

resource "grafana_dashboard" "karpenter" {
  config_json = file("${path.module}/karpenter-dashboard.json")
}

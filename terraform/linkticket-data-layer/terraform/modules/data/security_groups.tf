locals {
  name_prefix = "${var.project_name}-${var.env}"
}

# RDS: 3306은 EKS 서브넷 CIDR에서만 허용. egress 규칙은 두지 않는다(SG는 stateful이라 응답은 허용됨)
resource "aws_security_group" "rds" {
  name        = "${local.name_prefix}-rds-sg"
  description = "RDS MariaDB - EKS private subnets only"
  vpc_id      = var.vpc_id

  tags = {
    Name = "${local.name_prefix}-rds-sg"
  }
}

resource "aws_vpc_security_group_ingress_rule" "rds_from_eks" {
  for_each = toset(var.app_ingress_cidrs)

  security_group_id = aws_security_group.rds.id
  description       = "MariaDB from EKS subnet ${each.value}"
  ip_protocol       = "tcp"
  from_port         = 3306
  to_port           = 3306
  cidr_ipv4         = each.value
}

# ElastiCache: 6379는 EKS 서브넷 CIDR에서만 허용.
# 파드 단위(booking만) 통제는 NetworkPolicy egress(ipBlock: 캐시 서브넷 CIDR)가 담당한다 (계획서 6.3절 1·2번)
resource "aws_security_group" "redis" {
  name        = "${local.name_prefix}-redis-sg"
  description = "ElastiCache Redis - EKS private subnets only"
  vpc_id      = var.vpc_id

  tags = {
    Name = "${local.name_prefix}-redis-sg"
  }
}

resource "aws_vpc_security_group_ingress_rule" "redis_from_eks" {
  for_each = toset(var.app_ingress_cidrs)

  security_group_id = aws_security_group.redis.id
  description       = "Redis TLS from EKS subnet ${each.value}"
  ip_protocol       = "tcp"
  from_port         = 6379
  to_port           = 6379
  cidr_ipv4         = each.value
}

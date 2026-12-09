terraform {
  required_version = ">= 1.10.0"

  backend "s3" {
    bucket       = "linkticket-tfstate-2026-dev"
    key          = "dev/soar/terraform.tfstate"
    region       = "ap-northeast-2"
    encrypt      = true
    use_lockfile = true
  }

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.80"
    }
  }
}

provider "aws" {
  region = "ap-northeast-2"

  default_tags {
    tags = {
      Project   = "linkticket"
      Env       = "dev"
      Layer     = "security"
      ManagedBy = "terraform"
    }
  }
}

data "terraform_remote_state" "eks" {
  backend = "s3"

  config = {
    bucket = "linkticket-tfstate-2026-dev"
    key    = "dev/eks/terraform.tfstate"
    region = "ap-northeast-2"
  }
}

data "aws_iam_openid_connect_provider" "eks" {
  url = data.terraform_remote_state.eks.outputs.oidc_issuer_url
}

locals {
  oidc_issuer_hostpath = trimprefix(
    data.terraform_remote_state.eks.outputs.oidc_issuer_url,
    "https://"
  )
}

resource "aws_sqs_queue" "soar_events" {
  name                       = "linkticket-dev-soar-events"
  message_retention_seconds  = 345600
  visibility_timeout_seconds = 60

  sqs_managed_sse_enabled = true

  tags = {
    Name = "linkticket-dev-soar-events"
  }
}

data "aws_iam_policy_document" "falcosidekick_assume" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [data.aws_iam_openid_connect_provider.eks.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.oidc_issuer_hostpath}:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.oidc_issuer_hostpath}:sub"
      values   = ["system:serviceaccount:falco:falco-falcosidekick"]
    }
  }
}

resource "aws_iam_role" "falcosidekick" {
  name               = "linkticket-dev-falcosidekick-role"
  assume_role_policy = data.aws_iam_policy_document.falcosidekick_assume.json

  tags = {
    Name = "linkticket-dev-falcosidekick-role"
  }
}

data "aws_iam_policy_document" "falcosidekick_sqs" {
  statement {
    effect    = "Allow"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.soar_events.arn]
  }
}

resource "aws_iam_role_policy" "falcosidekick_sqs" {
  name   = "linkticket-dev-falcosidekick-sqs-policy"
  role   = aws_iam_role.falcosidekick.id
  policy = data.aws_iam_policy_document.falcosidekick_sqs.json
}

output "soar_sqs_queue_name" {
  value = aws_sqs_queue.soar_events.name
}

output "soar_sqs_queue_url" {
  value = aws_sqs_queue.soar_events.url
}

output "soar_sqs_queue_arn" {
  value = aws_sqs_queue.soar_events.arn
}

output "falcosidekick_role_arn" {
  value = aws_iam_role.falcosidekick.arn
}

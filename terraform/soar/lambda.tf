data "aws_iam_policy_document" "lambda_assume" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}
resource "aws_iam_role" "soar_lambda" {
  name               = "linkticket-dev-soar-lambda-role"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

data "aws_s3_bucket" "security_evidence" {
  bucket = "linkticket-security-evidence-797260139437"
}

resource "aws_dynamodb_table" "soar_correlation" {
  name         = "linkticket-dev-soar-correlation"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "source_ip"
  range_key    = "event_key"

  attribute {
    name = "source_ip"
    type = "S"
  }

  attribute {
    name = "event_key"
    type = "S"
  }

  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }

  tags = {
    Name        = "linkticket-dev-soar-correlation"
    Environment = "dev"
    Project     = "linkticket"
  }
}
data "aws_iam_policy_document" "lambda_permissions" {
  statement {
    effect = "Allow"

    actions = [
      "sqs:ReceiveMessage",
      "sqs:DeleteMessage",
      "dynamodb:PutItem",
      "dynamodb:Query",
      "sqs:GetQueueAttributes"
    ]

    resources = [aws_sqs_queue.soar_events.arn, aws_dynamodb_table.soar_correlation.arn]
  }

  statement {
    effect = "Allow"

    actions = [
      "s3:GetObject"
    ]

    resources = [
      "${data.aws_s3_bucket.security_evidence.arn}/alb-access-logs/linkticket-dev/AWSLogs/797260139437/elasticloadbalancing/ap-northeast-2/*.log.gz",
      "${data.aws_s3_bucket.security_evidence.arn}/alb-access-logs/linkticket-dev/AWSLogs/797260139437/elasticloadbalancing/ap-northeast-2/*/*/*/*.log.gz"
    ]
  }

  statement {
    effect = "Allow"

    actions = [
      "logs:CreateLogGroup",
      "logs:CreateLogStream",
      "logs:PutLogEvents"
    ]

    resources = [
      "arn:aws:logs:ap-northeast-2:797260139437:log-group:/aws/lambda/linkticket-dev-soar-processor:*"
    ]
  }
  statement {
    effect = "Allow"

    actions = [
      "wafv2:GetIPSet",
      "wafv2:UpdateIPSet"
    ]

    resources = [
      aws_wafv2_ip_set.soar_blocklist.arn
    ]
  }
}

resource "aws_iam_role_policy" "soar_lambda" {
  name   = "linkticket-dev-soar-lambda-policy"
  role   = aws_iam_role.soar_lambda.id
  policy = data.aws_iam_policy_document.lambda_permissions.json
}

resource "aws_cloudwatch_log_group" "soar_lambda" {
  name              = "/aws/lambda/linkticket-dev-soar-processor"
  retention_in_days = 14
}

resource "aws_lambda_function" "soar_processor" {
  function_name = "linkticket-dev-soar-processor"
  role          = aws_iam_role.soar_lambda.arn

  filename         = "${path.module}/lambda_src/function.zip"
  source_code_hash = filebase64sha256("${path.module}/lambda_src/function.zip")

  handler     = "handler.handler"
  runtime     = "python3.13"
  timeout     = 30
  memory_size = 128

  environment {
    variables = {
      DRY_RUN            = "true"
      TRUSTED_IPS        = "112.221.246.164/32"
      ALB_LOG_BUCKET     = data.aws_s3_bucket.security_evidence.id
      ALB_LOG_PREFIX     = "alb-access-logs/linkticket-dev/AWSLogs/797260139437/elasticloadbalancing/ap-northeast-2/"
      CORRELATION_TABLE  = aws_dynamodb_table.soar_correlation.name
      WAF_IP_SET_NAME    = aws_wafv2_ip_set.soar_blocklist.name
      WAF_IP_SET_ID      = aws_wafv2_ip_set.soar_blocklist.id
      WAF_IP_SET_SCOPE   = "REGIONAL"
      AUTO_BLOCK_ENABLED = "false"
    }
  }
  depends_on = [
    aws_iam_role_policy.soar_lambda,
    aws_cloudwatch_log_group.soar_lambda
  ]

  tags = {
    Name = "linkticket-dev-soar-processor"
  }
}

resource "aws_lambda_event_source_mapping" "soar_sqs" {
  event_source_arn = aws_sqs_queue.soar_events.arn
  function_name    = aws_lambda_function.soar_processor.arn

  batch_size                         = 1
  maximum_batching_window_in_seconds = 0
  function_response_types            = ["ReportBatchItemFailures"]

  depends_on = [
    aws_iam_role_policy.soar_lambda
  ]
}

resource "aws_lambda_permission" "allow_s3_alb_logs" {
  statement_id   = "AllowS3InvokeForALBLogs"
  action         = "lambda:InvokeFunction"
  function_name  = aws_lambda_function.soar_processor.function_name
  principal      = "s3.amazonaws.com"
  source_arn     = data.aws_s3_bucket.security_evidence.arn
  source_account = "797260139437"
}

resource "aws_s3_bucket_notification" "alb_logs" {
  bucket = data.aws_s3_bucket.security_evidence.id

  lambda_function {
    lambda_function_arn = aws_lambda_function.soar_processor.arn
    events              = ["s3:ObjectCreated:*"]
    filter_prefix       = "alb-access-logs/linkticket-dev/AWSLogs/797260139437/elasticloadbalancing/ap-northeast-2/"
    filter_suffix       = ".log.gz"
  }

  depends_on = [
    aws_lambda_permission.allow_s3_alb_logs
  ]
}

output "soar_lambda_function_name" {
  value = aws_lambda_function.soar_processor.function_name
}

output "soar_lambda_role_arn" {
  value = aws_iam_role.soar_lambda.arn
}

resource "aws_wafv2_ip_set" "soar_blocklist" {
  name               = "linkticket-dev-soar-blocklist"
  description        = "SOAR managed IPv4 blocklist"
  scope              = "REGIONAL"
  ip_address_version = "IPV4"
  addresses          = []

  lifecycle {
    ignore_changes = [addresses]
  }

  tags = {
    Name = "linkticket-dev-soar-blocklist"
  }
}

output "soar_waf_ip_set_arn" {
  value = aws_wafv2_ip_set.soar_blocklist.arn
}

output "soar_waf_ip_set_id" {
  value = aws_wafv2_ip_set.soar_blocklist.id
}
resource "aws_lambda_permission" "allow_cloudwatch_logs_waf" {
  statement_id   = "AllowWAFCloudWatchLogsInvoke"
  action         = "lambda:InvokeFunction"
  function_name  = aws_lambda_function.soar_processor.function_name
  principal      = "logs.ap-northeast-2.amazonaws.com"
  source_arn     = "arn:aws:logs:ap-northeast-2:797260139437:log-group:aws-waf-logs-linkticket-dev:*"
  source_account = "797260139437"
}

resource "aws_cloudwatch_log_subscription_filter" "waf_to_soar" {
  name            = "linkticket-dev-waf-to-soar"
  log_group_name  = "aws-waf-logs-linkticket-dev"
  destination_arn = aws_lambda_function.soar_processor.arn
  filter_pattern  = ""

  depends_on = [
    aws_lambda_permission.allow_cloudwatch_logs_waf
  ]
}

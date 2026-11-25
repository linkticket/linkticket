output "backup_vault_name" {
  value = aws_backup_vault.this.name
}

output "backup_plan_id" {
  value = aws_backup_plan.this.id
}

output "backup_role_arn" {
  description = "수동 백업(start-backup-job)·복원 시 --iam-role-arn 값"
  value       = aws_iam_role.backup.arn
}

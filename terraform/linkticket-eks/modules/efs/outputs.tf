output "efs_file_system_id" {
  value = aws_efs_file_system.media.id
}

output "efs_file_system_arn" {
  value = aws_efs_file_system.media.arn
}

output "efs_dns_name" {
  value = aws_efs_file_system.media.dns_name
}

output "efs_security_group_id" {
  value = aws_security_group.efs.id
}

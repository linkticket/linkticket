output "vpc_id" {
  value = aws_vpc.this.id
}

output "vpc_cidr" {
  value = aws_vpc.this.cidr_block
}

output "public_subnet_ids" {
  value = aws_subnet.public[*].id
}

output "public_subnet_cidrs" {
  description = "ALB Ingress -> App NetworkPolicy ipBlock 용"
  value       = aws_subnet.public[*].cidr_block
}

output "private_eks_subnet_ids" {
  value = aws_subnet.private_eks[*].id
}

output "private_eks_subnet_cidrs" {
  description = "RDS & Redis 보안그룹 인바운드 허용용 EKS 서브넷 CIDR"
  value       = aws_subnet.private_eks[*].cidr_block
}

output "private_db_subnet_ids" {
  value = aws_subnet.private_db[*].id
}

output "private_db_subnet_cidrs" {
  description = "App -> RDS(3306) NetworkPolicy ipBlock 용"
  value       = aws_subnet.private_db[*].cidr_block
}

output "private_cache_subnet_ids" {
  value = aws_subnet.private_cache[*].id
}

output "private_cache_subnet_cidrs" {
  description = "booking -> Redis(6379) NetworkPolicy ipBlock 용"
  value       = aws_subnet.private_cache[*].cidr_block
}

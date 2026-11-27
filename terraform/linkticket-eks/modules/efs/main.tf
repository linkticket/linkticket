resource "aws_efs_file_system" "media" {
  creation_token   = "${var.project}-${var.env}-media-efs"
  encrypted        = true
  kms_key_id       = var.kms_key_arn
  performance_mode = "generalPurpose"
  throughput_mode  = "bursting"

  lifecycle_policy {
    transition_to_ia = "AFTER_30_DAYS"
  }

  lifecycle {
    prevent_destroy = true
  }

  tags = {
    Name = "${var.project}-${var.env}-media-efs"
  }
}

resource "aws_security_group" "efs" {
  name        = "${var.project}-${var.env}-efs-sg"
  description = "Allow NFS (2049) from EKS private subnets"
  vpc_id      = var.vpc_id

  ingress {
    description = "NFS from EKS private subnets"
    from_port   = 2049
    to_port     = 2049
    protocol    = "tcp"
    cidr_blocks = var.private_eks_subnet_cidrs
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name = "${var.project}-${var.env}-efs-sg"
  }
}

resource "aws_efs_mount_target" "this" {
  count           = length(var.private_eks_subnet_ids)
  file_system_id  = aws_efs_file_system.media.id
  subnet_id       = var.private_eks_subnet_ids[count.index]
  security_groups = [aws_security_group.efs.id]
}

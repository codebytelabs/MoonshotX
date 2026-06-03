#!/usr/bin/env bash

VM_IP="ec2-3-104-30-177.ap-southeast-2.compute.amazonaws.com"
VM_USER="ubuntu"
SSH_KEY="/Users/vishnuvardhanmedara/AwsCodebyte6Ubuntu-VM4-key.pem"
SSH_CMD="ssh -i $SSH_KEY -o StrictHostKeyChecking=no $VM_USER@$VM_IP"

echo "Setting up IBeam on VM4..."

$SSH_CMD 'bash -s' << 'REMOTE_EOF'
  mkdir -p /home/ubuntu/ibeam
  
  # Create start script
  cat > /home/ubuntu/ibeam/start_ibeam.sh << 'EOF'
#!/usr/bin/env bash
echo "Starting IBeam Container..."
docker run --name ibeam -d \
  --restart always \
  --env-file /home/ubuntu/ibeam/env.ibeam \
  -p 4002:5000 \
  voyz/ibeam:latest
EOF
  chmod +x /home/ubuntu/ibeam/start_ibeam.sh

  # Create restart script
  cat > /home/ubuntu/ibeam/restart_ibeam.sh << 'EOF'
#!/usr/bin/env bash
docker rm -f ibeam || true
./start_ibeam.sh
EOF
  chmod +x /home/ubuntu/ibeam/restart_ibeam.sh

  # Create stop script
  cat > /home/ubuntu/ibeam/stop_ibeam.sh << 'EOF'
#!/usr/bin/env bash
docker rm -f ibeam
EOF
  chmod +x /home/ubuntu/ibeam/stop_ibeam.sh

  # Create template environment variables file
  if [ ! -f /home/ubuntu/ibeam/env.ibeam ]; then
    cat > /home/ubuntu/ibeam/env.ibeam << 'EOF'
# IBeam Configuration
IBEAM_ACCOUNT=YOUR_PAPER_ACCOUNT_USERNAME
IBEAM_PASSWORD=YOUR_PAPER_ACCOUNT_PASSWORD
IBEAM_PAPER=True
IBEAM_PAGE_LOAD_TIMEOUT=60
IBEAM_ERROR_SCREENSHOTS=True
IBEAM_MAX_FAILED_AUTH=5
EOF
    echo "Created fresh env.ibeam template."
  else
    echo "env.ibeam already exists, preserving it."
  fi

REMOTE_EOF

echo ""
echo "✅ IBeam scripts have been created on VM4 at /home/ubuntu/ibeam"
echo "Next steps:"
echo "1. SSH into the VM: ssh -i $SSH_KEY ubuntu@$VM_IP"
echo "2. Edit the credentials: nano /home/ubuntu/ibeam/env.ibeam"
echo "3. Start the gateway: /home/ubuntu/ibeam/start_ibeam.sh"
echo "4. Check the logs to ensure successful login: docker logs -f ibeam"

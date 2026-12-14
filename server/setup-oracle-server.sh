#!/usr/bin/env bash
# ============================================================================
# DRITA JULE SMP - Automatisk oppsett for Oracle Cloud (Ubuntu) & Hetzner Cloud
# Kjør dette skriptet på den nye Linux-serveren:
#   chmod +x setup-oracle-server.sh && ./setup-oracle-server.sh
# ============================================================================
set -euo pipefail

echo "🎄 Starter oppsett av Drita Jule SMP Server (Minecraft 26.3 Fabric)..."

# 1. Installer Docker og Git hvis det ikke allerede finnes
if ! command -v docker &> /dev/null; then
    echo "📦 Installerer Docker..."
    sudo apt-get update -y
    sudo apt-get install -y ca-certificates curl gnupg git ufw iptables-persistent
    curl -fsSL https://get.docker.com | sudo sh
    sudo usermod -aG docker "$USER" || true
fi

# 2. Åpne brannmur-porter i Linux (VIKTIG på Oracle Cloud Ubuntu-instanser!)
# Oracle Cloud har strenge iptables-regler som blokkerer porter selv om du åpner i nettleseren.
echo "🔓 Åpner brannmur-porter for Minecraft (25565/tcp), Voice Chat (24454/udp) og Nettside (80/443)..."
sudo iptables -I INPUT -p tcp --dport 25565 -j ACCEPT
sudo iptables -I INPUT -p udp --dport 24454 -j ACCEPT
sudo iptables -I INPUT -p tcp --dport 80 -j ACCEPT
sudo iptables -I INPUT -p tcp --dport 443 -j ACCEPT
sudo iptables -I INPUT -p udp --dport 443 -j ACCEPT
if command -v netfilter-persistent &> /dev/null; then
    sudo netfilter-persistent save || true
fi
if command -v ufw &> /dev/null; then
    sudo ufw allow 25565/tcp || true
    sudo ufw allow 24454/udp || true
    sudo ufw allow 80/tcp || true
    sudo ufw allow 443/tcp || true
    sudo ufw allow 443/udp || true
fi

# 3. Opprett .env hvis den ikke finnes
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if [ ! -f .env ]; then
    cp .env.example .env
    echo "⚠️  Opprettet server/.env fra malen. Husk å legge inn brukernavn i MC_OPS og MC_WHITELIST!"
fi

# 4. Start serveren med Docker Compose
echo "🚀 Starter Drita Jule SMP, Backup-container og Nettside (Caddy + Web)..."
sudo docker compose up -d

echo ""
echo "============================================================================"
echo "✅ Drita Jule SMP og nettsiden starter nå opp i bakgrunnen!"
echo "============================================================================"
echo "🌐 Nettside: https://mc.drita.no (husk A-record i DNS og port 80/443 i Oracle VCN!)"
echo "📌 Sjekk oppstartsloggen:"
echo "   sudo docker logs -f drita-jule-smp"
echo "   sudo docker logs -f drita-jule-caddy"
echo ""
echo "📌 Når serveren er klar, forhåndsgenerer verdenen med Chunky (så dere slipper lag):"
echo "   sudo docker exec drita-jule-smp rcon-cli chunky radius 4000"
echo "   sudo docker exec drita-jule-smp rcon-cli chunky start"
echo ""
echo "📌 Legg til en venn på Whitelist:"
echo "   sudo docker exec drita-jule-smp rcon-cli whitelist add Brukernavn"
echo "============================================================================"

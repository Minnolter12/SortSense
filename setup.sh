#!/usr/bin/env bash

# Exit immediately if a command exits with a non-zero status
set -e

echo "🚀 Starting SortSense Setup for Linux/macOS..."

# 1. Check Python
if ! command -v python3 &> /dev/null; then
    echo "❌ Python 3 is not installed. Please install Python 3 and try again."
    exit 1
fi

# 2. Virtual Environment Setup
echo "📦 Setting up Python virtual environment..."
if [ ! -d ".venv" ]; then
    python3 -m venv .venv
fi

# Activate venv
source .venv/bin/activate

# Install dependencies
echo "📥 Installing Python dependencies..."
pip install --upgrade pip
pip install -r requirements.txt

echo ""
echo "✅ Setup Complete!"
echo "--------------------------------------------------------"
echo "To launch the SortSense UI, run:"
echo "  source .venv/bin/activate"
echo "  python -m app.gui"
echo "--------------------------------------------------------"
echo "Optional local AI (not needed for any core feature): see INSTALL.md"

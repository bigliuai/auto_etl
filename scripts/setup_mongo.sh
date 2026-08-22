#!/bin/bash
# Setup MongoDB for auto_etl proposal storage.
# Run this once on the dev machine (laptop or GB10).

set -e

echo "=== 1. Starting MongoDB via Docker ==="
docker compose up -d
echo "   MongoDB running on localhost:27017"

echo ""
echo "=== 2. Installing pymongo ==="
pip install "pymongo>=4.7"

echo ""
echo "=== 3. Verifying connection ==="
python3 -c "
from pymongo import MongoClient
client = MongoClient('mongodb://localhost:27017', serverSelectionTimeoutMS=3000)
client.admin.command('ping')
print('   MongoDB is reachable')
client.close()
"

echo ""
echo "=== Done ==="
echo "MongoDB is ready. Start the app with:"
echo "  cd backend && uvicorn app.main:app --reload"

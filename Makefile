.PHONY: install api web worker test build seed clean

install:
	cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
	cd frontend && npm install

seed:
	cd backend && .venv/bin/python -m app.seed

api:
	cd backend && .venv/bin/uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

web:
	cd frontend && npm run dev

worker:
	cd backend && .venv/bin/python -m app.worker --interval 15

test:
	cd backend && .venv/bin/python -m pytest -q

build:
	cd frontend && npm run build

clean:
	rm -f backend/nightowl.db backend/test_nightowl.db backend/smoke*.db
	rm -rf frontend/dist

.PHONY: install migrate seed lint test run prod logs

install:
	pip install -r requirements.txt -r requirements-dev.txt

migrate:
	python manage.py migrate

seed:
	python manage.py seed_demo --reset --solve

lint:
	ruff check .

test:
	python manage.py test tests -v 2

run:
	python manage.py runserver 0.0.0.0:8000

prod:
	docker compose up -d --build

logs:
	docker compose logs -f web

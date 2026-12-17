PYTHON ?= python3
VENV ?= .venv
VENV_PYTHON = $(VENV)/bin/python

.PHONY: setup

setup:
	$(PYTHON) -m venv $(VENV)
	$(VENV_PYTHON) -m pip install --upgrade pip
	$(VENV_PYTHON) -m pip install -e '.[test]'

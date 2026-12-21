PYTHON ?= python3

.PHONY: run test

run:  ## start the console on http://127.0.0.1:8770
	PYTHONPATH=src $(PYTHON) -m skydive_lab $(ARGS)

test:  ## unit tests
	PYTHONPATH=src $(PYTHON) -m unittest discover -s tests -v

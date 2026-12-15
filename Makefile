.PHONY: image test selftest run demo

image:
	docker build -t nerv-sandbox:latest sandbox/

test:
	python3 -m pytest -q

selftest: image
	python3 -m harness.selftest

run: image
	python3 -m harness.run tasks/001-fizzbuzz

demo: image
	./demo.sh

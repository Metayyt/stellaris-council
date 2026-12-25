.PHONY: test demo bridge ui app

PYTHON ?= python3

test:
	PYTHONPATH=src $(PYTHON) -m unittest discover -s tests -v

demo:
	PYTHONPATH=src $(PYTHON) -m stellaris_council demo --turns 2

bridge:
	bash native/macos_bridge/build_macos.sh

ui:
	PYTHONPATH=src $(PYTHON) -m stellaris_council ui --open

app:
	bash native/macos_app/build_app.sh

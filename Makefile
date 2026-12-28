.PHONY: reproduce

# Explicit local dataset; never downloads or substitutes demonstration fixtures.
reproduce:
	@test -n "$(DATA)" || (echo "Usage: make reproduce DATA=/path/to/CashierData.csv"; exit 2)
	@PYTHON="$(or $(PYTHON),python)" bash scripts/reproduce.sh --source "$(DATA)" $(if $(OUTPUT),--output "$(OUTPUT)")

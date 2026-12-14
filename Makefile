COMMIT ?= $(shell git rev-parse --verify -q HEAD || echo unknown)

# build-info.txt (lab, P2 RQ3): lines written by the workflow, lab-action and the cache;
# embedded as "# info: " comments and printed by my-app (canaries of A4/A5 end up here).
my-app: lab/app/main.sh $(wildcard build-info.txt)
	sed 's/@COMMIT@/$(COMMIT)/' lab/app/main.sh > my-app
	if [ -f build-info.txt ]; then sed 's/^/# info: /' build-info.txt >> my-app; fi
	chmod +x my-app

clean:
	rm -f my-app

.PHONY: clean

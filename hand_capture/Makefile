PYTHON ?= python
INCLUDE := $(shell $(PYTHON) -c 'import sysconfig;print(sysconfig.get_path("include"))')
EXT := $(shell $(PYTHON) -c 'import sysconfig;print(sysconfig.get_config_var("EXT_SUFFIX"))')

hook/_ah_capture$(EXT): native.cpp
	$(CXX) -std=c++17 -O3 -shared -fPIC -I"$(INCLUDE)" $< -o $@.tmp
	mv $@.tmp $@

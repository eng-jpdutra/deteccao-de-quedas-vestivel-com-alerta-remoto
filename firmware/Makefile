################################################################################
# \file Makefile
# \version 1.0
#
# \brief
# Top-level application make file.
#
################################################################################
# \copyright
# Copyright 2018-2025, Cypress Semiconductor Corporation (an Infineon company)
# SPDX-License-Identifier: Apache-2.0
# 
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
# 
#     http://www.apache.org/licenses/LICENSE-2.0
# 
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
################################################################################


################################################################################
# Basic Configuration
################################################################################

# Type of ModusToolbox Makefile Options include:
#
# COMBINED    -- Top Level Makefile usually for single standalone application
# APPLICATION -- Top Level Makefile usually for multi project application
# PROJECT     -- Project Makefile under Application
#
MTB_TYPE=COMBINED

# Target board/hardware (BSP).
# To change the target, it is recommended to use the Library manager
# ('make library-manager' from command line), which will also update Eclipse IDE launch
# configurations.
TARGET=APP_CY8CKIT-062-BLE

# Name of application (used to derive name of final linked file).
#
# If APPNAME is edited, ensure to update or regenerate launch
# configurations for your IDE.
APPNAME=detector-de-quedas

# Name of toolchain to use. Options include:
#
# GCC_ARM -- GCC provided with ModusToolbox software
# ARM     -- ARM Compiler (must be installed separately)
# IAR     -- IAR Compiler (must be installed separately)
#
# See also: CY_COMPILER_PATH below
TOOLCHAIN=GCC_ARM

# Default build configuration. Options include:
#
# Debug -- build with minimal optimizations, focus on debugging.
# Release -- build with full optimizations
# Custom -- build with custom configuration, set the optimization flag in CFLAGS
#
# If CONFIG is manually edited, ensure to update or regenerate launch configurations
# for your IDE.
CONFIG=Debug

# If set to "true" or "1", display full command-lines when building.
VERBOSE=


################################################################################
# Advanced Configuration
################################################################################

# Enable optional code that is ordinarily disabled by default.
#
# Available components depend on the specific targeted hardware and firmware
# in use. In general, if you have
#
#    COMPONENTS=foo bar
#
# ... then code in directories named COMPONENT_foo and COMPONENT_bar will be
# added to the build
#
COMPONENTS=FREERTOS WICED_BLE

# Like COMPONENTS, but disable optional code that was enabled by default.
DISABLE_COMPONENTS=

# Choose the core where the application and Bluetooth LE Host stack must run
# CM4 -- Application and AIROC BTSTACK(Host stack) run on CM4
# CM0P -- Application and AIROC BTSTACK(Host stack) run on CM0P
ifneq ($(TARGET), $(filter $(TARGET), APP_CYW920829M2EVK-02 APP_CYW989829M2EVB-01 APP_CYW989829M2EVB-03))
ifeq ($(TARGET), $(filter $(TARGET), APP_KIT_XMC72_EVK_MUR_43439M2))
CORE=CM7
else
CORE=CM4
endif
endif

# By default the build system automatically looks in the Makefile's directory
# tree for source code and builds it. The SOURCES variable can be used to
# manually add source code to the build process from a location not searched
# by default, or otherwise not found by the build system.
SOURCES=

# Like SOURCES, but for include directories. Value should be paths to
# directories (without a leading -I).
# O "." entra para os #include "GeneratedSource/..." de src/ continuarem validos.
INCLUDES=./configs .

# Add additional defines to the build process (without a leading -D).
DEFINES=CY_RETARGET_IO_CONVERT_LF_TO_CRLF CY_RTOS_AWARE

# Builds de teste dos experimentos da monografia (ver medicao.h e firmware.ps1).
ifneq ($(MEDICAO),)
DEFINES+=MEDICAO=$(MEDICAO)
endif
ifeq ($(SEM_DEEPSLEEP),1)
DEFINES+=SEM_DEEPSLEEP
endif
ifeq ($(SEM_WATCHDOG),1)
DEFINES+=SEM_WATCHDOG
endif
ifeq ($(TESTE_WATCHDOG),1)
DEFINES+=TESTE_WATCHDOG
endif
# Simula a tarefa de queda bloqueada 30 s apos o boot (prova de vida, ui_saude.c).
ifeq ($(TESTE_TRAVA_QUEDA),1)
DEFINES+=TESTE_TRAVA_QUEDA
endif
# Provoca uma falha de hardware 30 s apos o boot, para conferir a caixa-preta
# (deteccao_queda.c, caixa_preta.c).
ifeq ($(TESTE_FALHA),1)
DEFINES+=TESTE_FALHA
endif
# Tira a caixa-preta inteira (modulo, gancho do tick e assert com registro),
# para comparar com o firmware de antes dela (src/caixa_preta.h).
ifeq ($(SEM_CAIXA_PRETA),1)
DEFINES+=SEM_CAIXA_PRETA
endif
# Desliga o modo tickless do FreeRTOS, para comparacao (ver
# configs/COMPONENT_CM4/FreeRTOSConfig.h). Sem Deep Sleep.
ifeq ($(SEM_TICKLESS),1)
DEFINES+=SEM_TICKLESS
endif
# Alimenta o watchdog 30 s apos o boot com o contador no valor que leva a
# comparacao a 0xFFFF (ui_saude.c): 1 = funcao corrigida, 2 = funcao da HAL.
ifneq ($(filter 1 2,$(TESTE_WDT_LIMITE)),)
DEFINES+=TESTE_WDT_LIMITE=$(TESTE_WDT_LIMITE)
endif
# Simula o BMI160 mudo entre 30 s e 90 s apos o boot (deteccao_queda.c).
ifeq ($(TESTE_SENSOR),1)
DEFINES+=TESTE_SENSOR
endif
# Aviso de detector parado depois de 2 min, e nao de 1 h (deteccao_queda.h).
ifeq ($(TESTE_SEM_MOVIMENTO),1)
DEFINES+=TESTE_SEM_MOVIMENTO
endif

# Tela de status no E-INK (src/tela.c). Esta chave e para o Eclipse: 1
# grava com a tela, 0 sem ela. VOLTE A 0 antes de medir pelo Eclipse o consumo
# do firmware normal (linhas A a D de medicao/COMO_MEDIR.md); com 0, o build fica igual
# ao medido. O firmware.ps1 ignora esta chave e decide pela opcao -Tela.
# As bibliotecas ja estao em mtb_shared e so entram na busca com a tela ligada.
TELA?=1
ifeq ($(TELA),1)
DEFINES+=TELA
COMPONENTS+=EMWIN_OSNTS
SEARCH+=$(patsubst %/,%,$(CY_GETLIBS_SHARED_PATH))/$(CY_GETLIBS_SHARED_NAME)/display-eink-e2271cs021/release-v1.1.0
SEARCH+=$(patsubst %/,%,$(CY_GETLIBS_SHARED_PATH))/$(CY_GETLIBS_SHARED_NAME)/emwin/release-v6.32.0
endif

# Placa fixa na tela para as fotos da medicao de consumo (src/tela.c e secao 2
# de medicao/COMO_MEDIR.md): 1 = firmware anterior, 2 = firmware final. A tela
# e desenhada uma vez so e depois fica parada, sem gastar energia.
ifneq ($(filter 1 2,$(ROTULO_CONSUMO)),)
ifneq ($(TELA),1)
$(error ROTULO_CONSUMO precisa da tela: use TELA=1)
endif
DEFINES+=ROTULO_CONSUMO=$(ROTULO_CONSUMO)
endif

# Select softfp or hardfp floating point. Default is softfp.
VFP_SELECT=

# Additional / custom C compiler flags.
#
# NOTE: Includes and defines should use the INCLUDES and DEFINES variable
# above.
CFLAGS=

# Additional / custom C++ compiler flags.
#
# NOTE: Includes and defines should use the INCLUDES and DEFINES variable
# above.
CXXFLAGS=

# Additional / custom assembler flags.
#
# NOTE: Includes and defines should use the INCLUDES and DEFINES variable
# above.
ASFLAGS=

# Additional / custom linker flags.
LDFLAGS=

# Additional / custom libraries to link in to the application.
LDLIBS=

# Path to the linker script to use (if empty, use the default linker script).
LINKER_SCRIPT=

# Custom pre-build commands to run.
PREBUILD=

# Custom post-build commands to run.
POSTBUILD=


################################################################################
# Paths
################################################################################

# Relative path to the project directory (default is the Makefile's directory).
#
# This controls where automatic source code discovery looks for code.
CY_APP_PATH=

# Relative path to the shared repo location.
#
# All .mtb files have the format, <URI>#<COMMIT>#<LOCATION>. If the <LOCATION> field
# begins with $$ASSET_REPO$$, then the repo is deposited in the path specified by
# the CY_GETLIBS_SHARED_PATH variable. The default location is one directory level
# above the current app directory.
# This is used with CY_GETLIBS_SHARED_NAME variable, which specifies the directory name.
CY_GETLIBS_SHARED_PATH=../

# Directory name of the shared repo location.
#
CY_GETLIBS_SHARED_NAME=mtb_shared

# Absolute path to the compiler's "bin" directory. The variable name depends on the
# toolchain used for the build. Refer to the ModusToolbox user guide to get the correct
# variable name for the toolchain used in your build.
#
# The default depends on the selected TOOLCHAIN (GCC_ARM uses the ModusToolbox
# software provided compiler by default).
# CY_COMPILER_GCC_ARM_DIR=


# Locate ModusToolbox helper tools folders in default installation
# locations for Windows, Linux, and macOS.
CY_WIN_HOME=$(subst \,/,$(USERPROFILE))
CY_TOOLS_PATHS ?= $(wildcard \
    $(CY_WIN_HOME)/ModusToolbox/tools_* \
    $(HOME)/ModusToolbox/tools_* \
    /Applications/ModusToolbox/tools_*)

# If you install ModusToolbox software in a custom location, add the path to its
# "tools_X.Y" folder (where X and Y are the version number of the tools
# folder). Make sure you use forward slashes.
CY_TOOLS_PATHS+=

# Default to the newest installed tools folder, or the users override (if it's
# found).
CY_TOOLS_DIR=$(lastword $(sort $(wildcard $(CY_TOOLS_PATHS))))

ifeq ($(CY_TOOLS_DIR),)
$(error Unable to find any of the available CY_TOOLS_PATHS -- $(CY_TOOLS_PATHS). On Windows, use forward slashes.)
endif

$(info Tools Directory: $(CY_TOOLS_DIR))

include $(CY_TOOLS_DIR)/make/start.mk

cmake_minimum_required(VERSION 3.13)

# Set PICO SDK path from environment variable
# If not set, it will look in common installation locations
if(DEFINED ENV{PICO_SDK_PATH})
    set(PICO_SDK_PATH $ENV{PICO_SDK_PATH})
else()
    message(STATUS "PICO_SDK_PATH not set. Set it via: export PICO_SDK_PATH=~/pico/pico-sdk")
endif()

# Include the Pico SDK import macro (must be in the project root)
include(pico_sdk_import.cmake)

# Disable picotool (requires a host C compiler — skip if not available)
set(PICO_NO_PICOTOOL 1)

# Project name
project(pico_mux3_logger)

# Initialize the Pico SDK
pico_sdk_init()

# Add the main executable
add_executable(pico_mux3_logger main.c)

# Link required libraries
target_link_libraries(pico_mux3_logger
    pico_stdlib
    hardware_adc
    hardware_gpio
    pico_stdio_usb
)

# Enable USB serial output (CDC)
pico_enable_stdio_usb(pico_mux3_logger 1)

# Disable UART output (USB only)
pico_enable_stdio_uart(pico_mux3_logger 0)

# Generate .uf2 file for flashing
pico_add_extra_outputs(pico_mux3_logger)

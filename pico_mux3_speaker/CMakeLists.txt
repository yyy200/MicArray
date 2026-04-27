cmake_minimum_required(VERSION 3.13)

# Set PICO SDK path from environment variable
if(DEFINED ENV{PICO_SDK_PATH})
    set(PICO_SDK_PATH $ENV{PICO_SDK_PATH})
else()
    message(STATUS "PICO_SDK_PATH not set. Set it via: export PICO_SDK_PATH=~/pico/pico-sdk")
endif()

# Include the Pico SDK import macro
include(pico_sdk_import.cmake)

# Disable picotool (requires a host C compiler — skip if not available)
set(PICO_NO_PICOTOOL 1)

# Project name
project(pico_mux3_speaker)

# Initialize the Pico SDK
pico_sdk_init()

# Add the main executable
add_executable(pico_mux3_speaker main.c)

# Link required libraries (added hardware_pwm for speaker output)
target_link_libraries(pico_mux3_speaker
    pico_stdlib
    hardware_adc
    hardware_gpio
    hardware_pwm
    pico_stdio_usb
)

# Enable USB serial output (CDC)
pico_enable_stdio_usb(pico_mux3_speaker 1)

# Disable UART output (USB only)
pico_enable_stdio_uart(pico_mux3_speaker 0)

# Generate .uf2 file for flashing
pico_add_extra_outputs(pico_mux3_speaker)

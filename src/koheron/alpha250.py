#!/usr/bin/env python
# -*- coding: utf-8 -*-

import numpy as np
from numpy.typing import NDArray

from .koheron import KoheronClient, command


class Alpha250(object):
    def __init__(self, client: KoheronClient) -> None:
        self.client = client

    # Clock generator

    @command(classname='ClockGenerator')
    def set_tcxo_clock(self, value: int) -> int:
        return self.client.recv_int32()

    @command(classname='ClockGenerator')
    def set_reference_clock(self, clkin: int) -> None:
        pass

    @command(classname='ClockGenerator')
    def set_sampling_frequency(self, fs_select: int) -> None:
        pass

    # Precision ADC

    @command(classname='PrecisionAdc', funcname='get_device_id')
    def get_precision_adc_id(self) -> int:
        return self.client.recv_uint32()

    @command(classname='PrecisionAdc', funcname='get_adc_values')
    def get_precision_adc_values(self) -> NDArray[np.float32]:
        return self.client.recv_array(8, dtype='float32')

    # Precision DAC

    @command(classname='PrecisionDac', funcname='set_dac_value')
    def set_precision_dac(self, channel: int, value: int) -> None:
        pass

    @command(classname='PrecisionDac', funcname='set_dac_value_volts')
    def set_precision_dac_volts(self, channel: int, voltage: float) -> None:
        pass

    # RF ADC

    @command(classname='Ltc2157')
    def set_timing(self, delay: int) -> None:
        pass

    # GPIO expander

    @command(classname='GpioExpander')
    def set_led(self, value: int) -> None:
        pass

    @command(classname='GpioExpander')
    def set_user_ios(self, value: int) -> None:
        pass

    @command(classname='GpioExpander')
    def get_inputs(self) -> int:
        return self.client.recv(fmt='I')

    # Temperature sensor

    @command(classname='TemperatureSensor')
    def get_temperatures(self) -> NDArray[np.float32]:
        return self.client.recv_array(3, dtype='float32')

    # Power monitor

    @command(classname='PowerMonitor')
    def get_shunt_voltage(self, index: int) -> float:
        return self.client.recv_float()

    @command(classname='PowerMonitor')
    def get_bus_voltage(self, index: int) -> float:
        return self.client.recv_float()

    # Misc

    @command(classname='Eeprom')
    def get_serial_number(self) -> int:
        return self.client.recv_uint32()

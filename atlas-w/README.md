This subdirectory contains the blueprints, datasheets of the parts used, the idea and the working protocol of a
watch which is able to connect to the internet, has an SDR for radio, all the necessary sensros, detachable LoRA modules to connect to my home computer or my homelab to transmit and receive data.


#Sensors
* BMI270 -- IMU
* BMM350 -- 3-axis magnetic sensor





#Board Design

* First of is the MCU, I am using a STM32C5A3CGU6, why? Good enough i guess, efficient cheap and gets the job done for me. It will be always on so I am using a 100nF capacitor, we wanna make sure that the traces are not wide or long, becuase they might cause an increase in inductance. Inductance is the opposition to the magnetic field, Lens's law, a flow of current produces a magnetic field. $V = L \frac{di}{dt}$ . At higher frequencies, especially when you go from MHz to GHz, inductance turns the capacitor from a noise filter to a high impedence blocker. I'm using kiCAD so i'll be listing down the part number that might only work if you're on some verison of kiCAD or somethign. The MCU that I'm using is identified by UFQFPN48. It is going to be always on, I am using a small 100nF capacitors for decoupling. I am using 3 100nF decoupler capacitors to filter out high frequency electrical noise, and a 4.7uF capacitor and a 2.2uF for the lower frequency fluctutionas, tthe 100nF handles 10 to 100 MHz -- for fast internal clock switching, and logic gate operations, 2.2uF 100kHz -- low MHz of electical noise -- this targtes the communication protocols, SPI - UART and other timers, 4.7uF is for low frequencies -- low kHz and below, major current spikes, like booting up, powering up a large circuit or intiializaing a large operation, like teh SDR and others. There is a 0 ohm resistor that connects MCU_VREF and connected to one of the VDD pins on the MCU, it acts as a bridge connecting to the MCU's analog reference to the always on 3.3 Voltage rail, 


The 100nF and the 1nF capacitor on the MCU_VREF form a bypass filter to keep the analog to digital converter (ADC) reference voltage completely flat, 100nF targets mid to hugh frequency noise, and the 1nF targets very high frequency RF noise that 100nF caps can't due to internal inductance.

10k Ohms on the MCU_BOOT0 is a standard pull down resistor, since we're using an STM32 micro-contoller, the logic must be held LOW during reset so teh chip boots from it's main internal flash memory, rather than the system bootloader

There is a 100k Ohm for SENS_EN acting as a weak pull-down ressitor, it ensures that sensor or the load switch is controlled by SENS_EN stays safely turned off by defualt while the MCY is resetting or its pins are floating --high impedence, that prevents power draw or false triggers. 

There is a time 32.768 kHz crystal oscilalator used for Real-Time Clock an dlow poer sleep timimg, these two 10pF cas are load caps required to mathc the crytsal's specificed load capacitance C_l, allowing it to resonate accurately and start up.


* Second -- we're going to be working on the 

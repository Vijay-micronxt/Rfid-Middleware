# RFID Reader

> **Current middleware**
>
> Run `python app_m.py` from the project folder with Flask, Werkzeug, requests and urllib3 installed. Open [Reader setup](http://localhost:5000/reader) and save the reader IP and credentials. GateControl detects the PC address automatically. Copy the **Reader endpoint** into the FX9600 configuration and update it if the PC address changes. The IP addresses below are examples.

## RFID Reader Connection requirements.

1. Switch - To connect the RFID reader and Middleware device in same network.
2. Antenna, Reader, Ethernet cables to connect.
3. LED/Buzzer for triggering.

## Connections.

1. Connect the Reader and Antenna using the cable (RFID Coaxial Antenna Cable).
2. Connect the Reader to the PoE+ port of the Switch.
3. Then connect the device (middleware) to the Switch.
4. Reader have default IP (ex: 192.168.1.124), so in the device, set the static IP like 192.168.1.x, for this, in the device (PC), go for,
   1. Network connection option.
   2. Set the IP (example: 192.168.1.4).
   3. Make sure the reader reachable from your device for this use `ping 192.168.1.124` in command prompt.
5. After it reached, in the PC, we can open the RFID’s reader web console in the browser using this link `https://192.168.1.124`. After opened, it asks for username and password, default username: admin and password: change, after logged in, change the password. The web console looks like this.

![FX9600 Reader Administration Console](docs/images/reader-console.png)

## Zebra IoT Connector

In this we need to configure the middleware, so for that go for **Communication -> Zebra IoT Connector -> Configuration**, in the configuration page, configure the endpoint.

![Zebra IoT Connector configuration and Add Endpoint button](docs/images/connector-configuration.png)

After reaching this Configuration page, click **Add Endpoint**, after this below screen appears

![HTTP POST endpoint configuration](docs/images/http-post.png)

In this, Select the endpoint type: **HTTP POST**, then give the endpoint name and endpoint description. Then in the URL, enter the url like this `http://<device(PC) IP>:5000/api/rfid`, if device IP is 192.168.1.4, then use `http://192.168.1.4:5000/api/rfid`. Set the Authentication Type: None. then click Add. then configure the tag interface.

![Tag Data Interface1 assignment](docs/images/tag-interface.png)

Select the **Tag Data Interface1**, in this we can see the Endpoint name, select that. Then click update.

## LED/Buzzer connection

And for the LED/Buzzer connection with reader, we can use the GPO ports in the RFID reader. There are green 12-pin terminal block.

![FX9600 12-pin GPIO terminal block assignments](docs/images/gpio-pinout.png)

> **Wiring example**
>
> The relay board model is unspecified. Disconnect power and verify voltage, current, grounding and input compatibility against the relay specifications and the [Zebra FX Series Integration Guide](https://www.zebra.com/content/dam/support-dam/en/documentation/unrestricted/guide/product/fxseries-ig-en.pdf#page=188) before wiring.

- Arduino GND - Reader GND
- Arduino GND - Relay GND
- Arduino 5V - Relay VCC
- Reader (GPO1, GPO4) - Relay (IN1, IN4), connect the arduino to laptop using USB cable.

## Middleware setup

After this all, then in the middleware application open that

![GateControl reader connection settings](docs/images/reader-setup.png)

Enter the details, then **Test reachability**, after it reachable, then **Save Settings**. Then click the Connect, this will connect the reader and middleware application.

![ERP notifications and tag report filter](docs/images/notifications.png)

In this, we can set the timing and message for notify in ERP. and Tag report filter duration time for reporting the same tag. In the below screen of RFID reading, we can click the **Start reading**, the scanning process get happens, the tag get detected and based on the condition the trigger works.

![RFID reading controls and live events](docs/images/rfid-reading.png)

## ERP integration with the middleware:

For the ERP integration, we can use this link [ERP](https://apparel-demo.storenxt.in/app/home). In this, go to search for RFID settings, in that navigate to Reader middleware section, there we can see the option for **Middleware URL**, in that we have to enter the base URL of middleware.

> For the example above, enter `http://192.168.1.4:5000` in ERP. Only the reader callback uses `/api/rfid`. The ERP server must be able to reach the base URL.

Then after do the Test Connection, it will check the reachability.

![Reader middleware settings in ERP](docs/images/erp-settings.png)

## Items send from ERP to middleware:

For the items send from ERP to middleware, go to RFID retail option, then select the RFID station. Then select the item to tag.

![RFID Station shortcut in RFID Retail](docs/images/rfid-retail.png)

![Selecting an item and entering a tag number](docs/images/rfid-station.png)

Then we need to enter the tag number for the item, then enter, click **Save tags** to send the item to middleware.

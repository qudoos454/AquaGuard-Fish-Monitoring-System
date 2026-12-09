#include <OneWire.h>
#include <DallasTemperature.h>

#define ONE_WIRE_BUS 2

// CORRECT SENSOR PINS
#define PH_PIN A1
#define TURB_PIN A0

OneWire oneWire(ONE_WIRE_BUS);
DallasTemperature sensors(&oneWire);

void setup() {
    Serial.begin(9600);
    sensors.begin();
}

void loop() {

    // =========================
    // Temperature - DS18B20
    // =========================

    sensors.requestTemperatures();

    float temp = sensors.getTempCByIndex(0);


    // =========================
    // pH - SEN0161
    // =========================

    int phRaw = analogRead(PH_PIN);

    float phVoltage =
        phRaw * (5.0 / 1023.0);

    // Your existing calibration formula
    float ph =
        -5.70 * phVoltage + 21.34;

    if (ph < 0)
        ph = 0;

    if (ph > 14)
        ph = 14;


    // =========================
    // Turbidity - SEN0189
    // =========================

    int turbRaw = analogRead(TURB_PIN);

    float turbVoltage =
        turbRaw * (5.0 / 1023.0);

    float turbidity =
        (1.0 - (turbVoltage / 5.0)) * 800.0;

    if (turbidity < 0)
        turbidity = 0;


    // =========================
    // AQUAGUARD FORMAT
    // =========================

    Serial.print(temp, 2);
    Serial.print(",");

    Serial.print(ph, 2);
    Serial.print(",");

    Serial.println(turbidity, 2);


    delay(3000);
}

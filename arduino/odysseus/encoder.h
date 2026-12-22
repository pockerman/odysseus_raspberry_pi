#ifndef ENCODER_H
#define ENCODER_H

#include <Arduino.h>

namespace odysseus
{

// A quadrature wheel encoder with channels A and B, decoded on every edge of
// both channels. The sketch attaches a CHANGE interrupt on both pins that
// calls update().
class QuadratureEncoder
{
public:
    // Set reversed when the encoder counts down while its wheel drives the
    // robot forward, as happens on one side when the motors are mirrored.
    QuadratureEncoder(uint8_t pin_a, uint8_t pin_b, bool reversed = false);

    // Configures the pins. Call from setup(), before attaching interrupts.
    void begin();

    // Call from the interrupt of either channel.
    void update();

    // Cumulative signed count since reset; positive is forward.
    long count() const;

    uint8_t pin_a() const { return pin_a_; }
    uint8_t pin_b() const { return pin_b_; }

private:
    uint8_t read_state_() const;

    uint8_t pin_a_;
    uint8_t pin_b_;
    bool reversed_;
    volatile uint8_t state_;
    volatile long count_;
};

}  // namespace odysseus

#endif

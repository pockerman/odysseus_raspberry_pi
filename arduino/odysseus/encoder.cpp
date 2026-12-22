#include "encoder.h"
#include "quadrature.h"

namespace odysseus
{

QuadratureEncoder::QuadratureEncoder(uint8_t pin_a, uint8_t pin_b, bool reversed)
    : pin_a_(pin_a), pin_b_(pin_b), reversed_(reversed), state_(0), count_(0)
{}

void QuadratureEncoder::begin()
{
    // Most motor encoders have open-collector outputs that need a pull-up.
    pinMode(pin_a_, INPUT_PULLUP);
    pinMode(pin_b_, INPUT_PULLUP);
    state_ = read_state_();
}

uint8_t QuadratureEncoder::read_state_() const
{
    return static_cast<uint8_t>((digitalRead(pin_a_) << 1) | digitalRead(pin_b_));
}

void QuadratureEncoder::update()
{
    const uint8_t current = read_state_();
    const int8_t step = quadrature_step(state_, current);
    count_ += reversed_ ? -step : step;
    state_ = current;
}

long QuadratureEncoder::count() const
{
    noInterrupts();
    const long value = count_;
    interrupts();
    return value;
}

}  // namespace odysseus

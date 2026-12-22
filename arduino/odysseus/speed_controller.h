#ifndef SPEED_CONTROLLER_H
#define SPEED_CONTROLLER_H

// Plain C++ with no Arduino calls, so it can also be compiled and tested on a PC.

namespace odysseus
{

// PID speed controller for one wheel, with feedforward.
//
// Takes a target and a measured speed (both in RPM) and returns a signed PWM
// duty. The feedforward term kf * target does most of the work; the PID terms
// correct what is left. The derivative acts on the measurement, so a new
// target does not cause a kick, and the integral stops growing while the
// output is saturated in the same direction (anti-windup).
class SpeedController
{
public:
    struct Gains
    {
        float kf;  // duty per RPM of target
        float kp;  // duty per RPM of error
        float ki;  // duty per RPM of error per second
        float kd;  // duty per RPM per second of change in measured speed
    };

    SpeedController(const Gains& gains, float output_limit)
        : gains_(gains), output_limit_(output_limit)
    {}

    // Forget the integral and the last measurement, e.g. after stopping.
    void reset()
    {
        integral_ = 0.0f;
        has_previous_ = false;
    }

    // dt is the time since the last update, in seconds.
    float update(float target, float measured, float dt)
    {
        const float error = target - measured;

        float derivative = 0.0f;
        if (has_previous_ && dt > 0.0f)
            derivative = -(measured - previous_measured_) / dt;
        previous_measured_ = measured;
        has_previous_ = true;

        const float candidate_integral = integral_ + error * dt;
        float output = gains_.kf * target + gains_.kp * error + gains_.ki * candidate_integral + gains_.kd * derivative;

        if (output > output_limit_)
        {
            output = output_limit_;
            if (error < 0.0f)
                integral_ = candidate_integral;
        }
        else if (output < -output_limit_)
        {
            output = -output_limit_;
            if (error > 0.0f)
                integral_ = candidate_integral;
        }
        else
        {
            integral_ = candidate_integral;
        }

        return output;
    }

private:
    Gains gains_;
    float output_limit_;
    float integral_ = 0.0f;
    float previous_measured_ = 0.0f;
    bool has_previous_ = false;
};

}  // namespace odysseus

#endif

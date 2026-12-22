#ifndef QUADRATURE_H
#define QUADRATURE_H

// Plain C++ with no Arduino calls, so it can also be compiled and tested on a PC.

#include <stdint.h>

namespace odysseus
{

// Count change for a quadrature encoder moving from state `previous` to state
// `current`, where a state is (A << 1) | B. Counting every edge of both
// channels gives four counts per encoder line ("x4" decoding).
//
// The sequence 00 -> 01 -> 11 -> 10 -> 00 counts up, the reverse counts down.
// No change, or a jump of two states (a missed edge), counts zero.
inline int8_t quadrature_step(uint8_t previous, uint8_t current)
{
    static const int8_t TABLE[16] = {
        //  current: 00  01  10  11
        0, 1, -1, 0,   // previous 00
        -1, 0, 0, 1,   // previous 01
        1, 0, 0, -1,   // previous 10
        0, -1, 1, 0,   // previous 11
    };
    return TABLE[((previous & 0x3) << 2) | (current & 0x3)];
}

}  // namespace odysseus

#endif

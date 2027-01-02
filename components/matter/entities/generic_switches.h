#pragma once

#include "esphome/core/defines.h"
#if defined(USE_MATTER) && defined(USE_BINARY_SENSOR)

#include "../matter_endpoints.h"
#include "esphome/components/binary_sensor/binary_sensor.h"
#include "esphome/core/helpers.h"

#include <atomic>
#include <cstdint>
#include <vector>

namespace esphome::matter {

// Turns a button into a Matter momentary switch.
//
// The main loop follows the presses and decides which events of the Switch
// cluster they are. The Matter thread generates them. Unlike a state, an event
// can't be replaced by a newer one, so they wait in a queue until Matter takes
// them.
class MatterGenericSwitchMapping : public MatterEndpointMappingBase {
 public:
  MatterGenericSwitchMapping(binary_sensor::BinarySensor *sensor, uint16_t endpoint_id, uint8_t multi_press_max);

  void initialize() override;

 protected:
  enum class Event : uint8_t {
    INITIAL_PRESS,
    LONG_PRESS,
    SHORT_RELEASE,
    LONG_RELEASE,
    MULTI_PRESS_ONGOING,
    MULTI_PRESS_COMPLETE,
  };
  struct QueuedEvent {
    Event event;
    uint8_t count;  // Number of presses, only of the multi press events
  };

  // Main loop
  void on_state_(bool pressed);
  void emit_(Event event, uint8_t count = 0);
  void schedule_();
  // Matter thread
  static void send_events(intptr_t context);

  binary_sensor::BinarySensor *sensor_;
  const uint8_t multi_press_max_;
  bool pressed_{false};
  bool long_pressed_{false};
  // Presses of the current sequence, at most one more than multi_press_max_.
  uint8_t press_count_{0};
  // Incremented on every press and release, which cancels the running timer.
  uint32_t generation_{0};

  Mutex queue_lock_;
  std::vector<QueuedEvent> queue_;
  std::atomic<bool> send_scheduled_{false};
};

}  // namespace esphome::matter

#endif  // USE_MATTER && USE_BINARY_SENSOR

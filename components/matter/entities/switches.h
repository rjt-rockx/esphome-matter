#pragma once

#include "esphome/core/defines.h"
#if defined(USE_MATTER) && defined(USE_SWITCH)

#include "../matter_endpoints.h"
#include "esphome/components/switch/switch.h"

#include <atomic>
#include <cstdint>

namespace esphome::matter {

// Keeps an ESPHome switch and the OnOff attribute of an endpoint equal.
//
// The switch is the source of truth. A Matter command is applied to the switch,
// and whatever state the switch ends up in is what Matter reports. Both
// directions always read the newest state instead of passing on each change, so
// they can't get stuck in different states.
class MatterSwitchMapping : public MatterEndpointMappingBase {
 public:
  MatterSwitchMapping(switch_::Switch *sw, uint16_t endpoint_id);

  void initialize() override;

 protected:
  // Main loop
  void apply_(bool on);
  void push_();
  // Matter thread
  static void write_attribute(intptr_t context);

  switch_::Switch *switch_;
  std::atomic<bool> state_{false};
  std::atomic<bool> write_scheduled_{false};
};

}  // namespace esphome::matter

#endif  // USE_MATTER && USE_SWITCH

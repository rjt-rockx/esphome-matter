#pragma once

#include "esphome/core/defines.h"
#if defined(USE_MATTER) && defined(USE_COVER)

#include "../matter_endpoints.h"
#include "esphome/components/cover/cover.h"

#include <app/clusters/window-covering-server/WindowCoveringDelegate.h>

#include <atomic>
#include <cstdint>

namespace esphome::matter {

// Keeps an ESPHome cover and the Window Covering cluster of an endpoint equal.
//
// The cover is the source of truth, like in MatterSwitchMapping. Commands arrive
// through the delegate of the cluster, and everything that Matter reports is
// derived from the newest state of the cover. Reporting doesn't call the
// delegate, so nothing is echoed back to the cover.
//
// Matter positions are percentages closed in hundredths: 0 is open and 10000 is
// closed. An ESPHome position of 1.0 is open.
class MatterCoverMapping : public MatterEndpointMappingBase, public chip::app::Clusters::WindowCovering::Delegate {
 public:
  MatterCoverMapping(cover::Cover *cover, uint16_t endpoint_id)
      : MatterEndpointMappingBase(endpoint_id), cover_(cover) {}

  void initialize() override;

  // Matter thread
  CHIP_ERROR HandleMovement(chip::app::Clusters::WindowCovering::WindowCoveringType type) override;
  CHIP_ERROR HandleStopMotion() override;

 protected:
  static constexpr int32_t NONE = -1;

  // Main loop
  void move_(int32_t lift, int32_t tilt);
  void stop_();
  void push_();
  // Matter thread
  void send_command_();
  static void write_attributes(intptr_t context);

  cover::Cover *cover_;

  // Matter thread: targets of the command that is being handled.
  int32_t command_lift_{NONE};
  int32_t command_tilt_{NONE};

  // Main loop: targets that Matter asked for and the cover is still working on.
  int32_t target_lift_{NONE};
  int32_t target_tilt_{NONE};
  // The cover may not have started moving yet.
  bool starting_{false};
  uint32_t command_count_{0};

  // Newest state, from the main loop to the Matter thread.
  std::atomic<uint16_t> lift_{0};
  std::atomic<uint16_t> lift_target_{0};
  std::atomic<uint16_t> tilt_{0};
  std::atomic<uint16_t> tilt_target_{0};
  std::atomic<uint8_t> operation_{0};
  std::atomic<bool> write_scheduled_{false};
};

}  // namespace esphome::matter

#endif  // USE_MATTER && USE_COVER

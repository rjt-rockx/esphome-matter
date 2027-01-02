#pragma once

#include "esphome/core/defines.h"
#if defined(USE_MATTER) && defined(USE_MATTER_FAN)

#include "../matter_endpoints.h"
#include "esphome/components/fan/fan.h"

#include <app/clusters/fan-control-server/fan-control-delegate.h>

#include <atomic>
#include <cstdint>

namespace esphome::matter {

// What the Fan Control cluster of an endpoint needs to look like for a fan. The
// traits of a fan are only known at runtime, so codegen calls these while it
// builds the endpoint.
uint8_t fan_mode_sequence(fan::Fan *fan);
bool add_fan_features(esp_matter::endpoint_t *endpoint, fan::Fan *fan);

// Keeps an ESPHome fan and the Fan Control cluster of an endpoint equal.
//
// The fan is the source of truth. The cluster keeps FanMode, PercentSetting and
// SpeedSetting consistent with each other and calls the delegate once per write.
// The resulting PercentSetting is applied to the fan, and whatever state the fan
// ends up in is what Matter reports.
class MatterFanMapping : public MatterEndpointMappingBase, public chip::app::Clusters::FanControl::Delegate {
 public:
  MatterFanMapping(fan::Fan *fan, uint16_t endpoint_id);

  void initialize() override;

  // Matter thread
  chip::Protocols::InteractionModel::Status HandleStep(chip::app::Clusters::FanControl::StepDirectionEnum direction,
                                                       bool wrap, bool lowest_off) override;
  void OnFanDriveStateChanged(const chip::app::Clusters::FanControl::FanDriveState &state) override;
  void OnRockSettingChanged(chip::BitMask<chip::app::Clusters::FanControl::RockBitmap> value) override;
  void OnAirflowDirectionChanged(chip::app::Clusters::FanControl::AirflowDirectionEnum value) override;

 protected:
  // Matter thread
  void request_(std::atomic<int> &target, int value);
  static void write_attributes(intptr_t context);
  // Main loop
  void apply_();
  void push_();

  fan::Fan *fan_;
  // Values written by Matter that still have to be applied, or -1.
  std::atomic<int> percent_{-1};
  std::atomic<int> oscillating_{-1};
  std::atomic<int> reverse_{-1};
  // The state of the fan that still has to be written to Matter.
  std::atomic<uint32_t> state_{0};
  std::atomic<bool> write_scheduled_{false};
  // Set while writing the state of the fan, so it isn't applied to the fan again.
  bool writing_{false};
};

}  // namespace esphome::matter

#endif  // USE_MATTER && USE_MATTER_FAN

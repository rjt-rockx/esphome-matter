#pragma once

#include "esphome/core/defines.h"
#if defined(USE_MATTER) && defined(USE_CLIMATE)

#include "../matter_endpoints.h"
#include "esphome/components/climate/climate.h"

#include <esp_matter.h>

#include <atomic>
#include <cmath>
#include <cstdint>

namespace esphome::matter {

// Called while the endpoint is built. The traits of the climate decide the
// heating, cooling and auto mode features and the setpoint limits.
void configure_thermostat(climate::Climate *climate, esp_matter::cluster::thermostat::config_t &config);
bool add_thermostat_limits(climate::Climate *climate, esp_matter::endpoint_t *endpoint);

// Keeps an ESPHome climate and the Thermostat cluster of an endpoint equal.
//
// The climate is the source of truth, like the switch of MatterSwitchMapping.
// Matter is never applied to the climate after a restart.
class MatterClimateMapping : public MatterEndpointMappingBase {
 public:
  MatterClimateMapping(climate::Climate *climate, uint16_t endpoint_id);

  void initialize() override;

 protected:
  // Main loop
  void apply_mode_(uint8_t system_mode);
  void apply_setpoint_(bool cooling, int16_t value);
  void correct_later_();
  void push_();
  // Matter thread
  static void write_attributes(intptr_t context);
  void write_attribute_(uint32_t attribute_id, esp_matter_attr_val_t value);

  climate::Climate *climate_;
  std::atomic<uint8_t> system_mode_{0};
  // In degrees Celsius, NAN if unknown.
  std::atomic<float> heating_{NAN};
  std::atomic<float> cooling_{NAN};
  std::atomic<float> local_temperature_{NAN};
  std::atomic<bool> write_scheduled_{false};
  // Matter thread
  bool bounds_removed_{false};
  bool reporting_{false};
};

}  // namespace esphome::matter

#endif  // USE_MATTER && USE_CLIMATE

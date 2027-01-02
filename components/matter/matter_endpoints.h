#pragma once

#include "esphome/core/defines.h"
#ifdef USE_MATTER
#include "esphome/core/log.h"

#include <esp_matter.h>
#include <esp_matter_cluster.h>

#include <cstdint>

namespace esphome::matter {

using MatterEndpointBuildFn = bool (*)(esp_matter::endpoint_t *);

struct MatterEndpointRegistration {
  uint16_t endpoint_id;
  MatterEndpointBuildFn build_fn;
};

// esp-matter defaults to turning lights and plugs off after a restart, at the
// lowest level and a fixed color temperature. Null keeps the previous state.
template<typename ConfigT> void keep_state_after_restart(ConfigT &config) {
  // The config of a device type contains those of its features.
  if constexpr (requires { config.on_off_lighting; })
    keep_state_after_restart(config.on_off_lighting);
  if constexpr (requires { config.level_control_lighting; })
    keep_state_after_restart(config.level_control_lighting);
  if constexpr (requires { config.color_control_color_temperature; })
    keep_state_after_restart(config.color_control_color_temperature);
  if constexpr (requires { config.start_up_on_off; })
    config.start_up_on_off = nullable<uint8_t>();
  if constexpr (requires { config.start_up_current_level; })
    config.start_up_current_level = nullable<uint8_t>();
  if constexpr (requires { config.start_up_color_temperature_mireds; })
    config.start_up_color_temperature_mireds = nullable<uint16_t>();
}

using MatterFeatureAddFn = esp_err_t (*)(esp_matter::cluster_t *);

inline esp_err_t add_feature(esp_matter::cluster_t *cluster, MatterFeatureAddFn add_fn) { return add_fn(cluster); }

template<typename ConfigT>
esp_err_t add_feature(esp_matter::cluster_t *cluster, esp_err_t (*add_fn)(esp_matter::cluster_t *, ConfigT *)) {
  ConfigT config{};
  keep_state_after_restart(config);
  return add_fn(cluster, &config);
}

class MatterEndpointMappingBase {
 public:
  explicit MatterEndpointMappingBase(uint16_t endpoint_id) : endpoint_id_(endpoint_id) {}
  virtual ~MatterEndpointMappingBase() = default;

  virtual void initialize() {}

  uint16_t endpoint_id() const { return this->endpoint_id_; }

 protected:
  bool has_server_cluster(uint32_t cluster_id) const;

  uint16_t endpoint_id_;
};

}  // namespace esphome::matter

#endif  // USE_MATTER

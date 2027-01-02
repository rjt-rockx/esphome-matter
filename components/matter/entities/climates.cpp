#include "esphome/core/defines.h"
#if defined(USE_MATTER) && defined(USE_CLIMATE)

#include "../matter_component.h"
#include "../matter_conversions.h"
#include "climates.h"
#include "esphome/core/log.h"

#include <esp_matter.h>
#include <lib/support/TypeTraits.h>
#include <platform/CHIPDeviceLayer.h>

#include <algorithm>
#include <optional>

static const char *const TAG = "matter";

namespace esphome::matter {

using namespace chip::app::Clusters;
namespace attributes = chip::app::Clusters::Thermostat::Attributes;
using SystemMode = Thermostat::SystemModeEnum;

// How long a climate may take to follow a command from Matter, before Matter is
// told what the climate does instead.
static constexpr uint32_t CLIMATE_SETTLE_TIME_MS = 1000;
static constexpr uint32_t SCHEDULE_RETRY_MS = 50;

namespace {

// What the thermostat can do, which follows from the modes of the climate.
struct Capabilities {
  bool heating;
  bool cooling;
  bool auto_mode;
};

Capabilities capabilities(const climate::ClimateTraits &traits) {
  bool heat_cool = traits.supports_mode(climate::CLIMATE_MODE_HEAT_COOL);
  bool heating = heat_cool || traits.supports_mode(climate::CLIMATE_MODE_HEAT);
  bool cooling = heat_cool || traits.supports_mode(climate::CLIMATE_MODE_COOL);
  bool auto_mode = heating && cooling && (heat_cool || traits.supports_mode(climate::CLIMATE_MODE_AUTO));
  return {heating, cooling, auto_mode};
}

bool two_point(const climate::ClimateTraits &traits) {
  return traits.has_feature_flags(climate::CLIMATE_SUPPORTS_TWO_POINT_TARGET_TEMPERATURE |
                                  climate::CLIMATE_REQUIRES_TWO_POINT_TARGET_TEMPERATURE);
}

// A climate can use another unit than Celsius, Matter can't.
float to_celsius(const climate::ClimateTraits &traits, float value) {
  switch (traits.get_temperature_unit()) {
    case TemperatureUnit::FAHRENHEIT:
      return (value - 32.0f) / 1.8f;
    case TemperatureUnit::KELVIN:
      return value - 273.15f;
    default:
      return value;
  }
}

float from_celsius(const climate::ClimateTraits &traits, float celsius) {
  switch (traits.get_temperature_unit()) {
    case TemperatureUnit::FAHRENHEIT:
      return celsius * 1.8f + 32.0f;
    case TemperatureUnit::KELVIN:
      return celsius + 273.15f;
    default:
      return celsius;
  }
}

// Matter temperatures are in hundredths of a degree.
int16_t to_centi(float celsius) {
  return static_cast<int16_t>(std::clamp(std::lround(celsius * 100.0f), -27315L, 32767L));
}

SystemMode to_system_mode(climate::ClimateMode mode, const Capabilities &can) {
  switch (mode) {
    case climate::CLIMATE_MODE_HEAT:
      return SystemMode::kHeat;
    case climate::CLIMATE_MODE_COOL:
      return SystemMode::kCool;
    case climate::CLIMATE_MODE_FAN_ONLY:
      return SystemMode::kFanOnly;
    case climate::CLIMATE_MODE_DRY:
      return SystemMode::kDry;
    case climate::CLIMATE_MODE_HEAT_COOL:
    case climate::CLIMATE_MODE_AUTO:
      // Matter has no mode for the AUTO of ESPHome, in which the device decides
      // what to do. Without both heating and cooling, there is only one thing.
      if (can.auto_mode)
        return SystemMode::kAuto;
      return can.heating ? SystemMode::kHeat : SystemMode::kCool;
    default:
      return SystemMode::kOff;
  }
}

std::optional<climate::ClimateMode> to_climate_mode(uint8_t system_mode, const climate::ClimateTraits &traits) {
  switch (static_cast<SystemMode>(system_mode)) {
    case SystemMode::kOff:
      return climate::CLIMATE_MODE_OFF;
    case SystemMode::kAuto:
      return traits.supports_mode(climate::CLIMATE_MODE_HEAT_COOL) ? climate::CLIMATE_MODE_HEAT_COOL
                                                                   : climate::CLIMATE_MODE_AUTO;
    case SystemMode::kCool:
      return climate::CLIMATE_MODE_COOL;
    case SystemMode::kHeat:
      return climate::CLIMATE_MODE_HEAT;
    case SystemMode::kFanOnly:
      return climate::CLIMATE_MODE_FAN_ONLY;
    case SystemMode::kDry:
      return climate::CLIMATE_MODE_DRY;
    default:
      return {};
  }
}

uint8_t control_sequence(const Capabilities &can) {
  using Sequence = Thermostat::ControlSequenceOfOperationEnum;
  if (can.heating && can.cooling)
    return chip::to_underlying(Sequence::kCoolingAndHeating);
  return chip::to_underlying(can.heating ? Sequence::kHeatingOnly : Sequence::kCoolingOnly);
}

}  // namespace

void configure_thermostat(climate::Climate *climate, esp_matter::cluster::thermostat::config_t &config) {
  namespace feature = esp_matter::cluster::thermostat::feature;

  Capabilities can = capabilities(climate->get_traits());
  if (!can.heating && !can.cooling)
    ESP_LOGE(TAG, "A Matter thermostat needs a climate with a heat, cool or heat_cool mode");
  if (can.heating)
    config.feature_flags |= feature::heating::get_id();
  if (can.cooling)
    config.feature_flags |= feature::cooling::get_id();
  if (can.auto_mode) {
    config.feature_flags |= feature::auto_mode::get_id();
    // ESPHome decides how far apart the setpoints have to be.
    config.features.auto_mode.min_setpoint_dead_band = 0;
  }
  config.control_sequence_of_operation = control_sequence(can);
}

// Matter refuses setpoints outside these limits, and SetpointRaiseLower stops at
// them.
bool add_thermostat_limits(climate::Climate *climate, esp_matter::endpoint_t *endpoint) {
  namespace attribute = esp_matter::cluster::thermostat::attribute;

  auto *cluster = esp_matter::cluster::get(endpoint, Thermostat::Id);
  if (cluster == nullptr)
    return false;
  auto traits = climate->get_traits();
  Capabilities can = capabilities(traits);
  int16_t min = to_centi(to_celsius(traits, traits.get_visual_min_temperature()));
  int16_t max = to_centi(to_celsius(traits, traits.get_visual_max_temperature()));
  if (can.heating && (attribute::create_abs_min_heat_setpoint_limit(cluster, min) == nullptr ||
                      attribute::create_abs_max_heat_setpoint_limit(cluster, max) == nullptr))
    return false;
  if (can.cooling && (attribute::create_abs_min_cool_setpoint_limit(cluster, min) == nullptr ||
                      attribute::create_abs_max_cool_setpoint_limit(cluster, max) == nullptr))
    return false;
  return true;
}

void MatterComponent::register_climate(climate::Climate *climate, uint16_t endpoint_id) {
  this->mappings_.push_back(new MatterClimateMapping(climate, endpoint_id));
}

MatterClimateMapping::MatterClimateMapping(climate::Climate *climate, uint16_t endpoint_id)
    : MatterEndpointMappingBase(endpoint_id), climate_(climate) {}

void MatterClimateMapping::initialize() {
  global_matter_component->register_attribute_callback(
      this->endpoint_id(), Thermostat::Id, attributes::SystemMode::Id, [this](const esp_matter_attr_val_t &value) {
        if (this->reporting_)
          return;
        uint8_t mode = value.val.u8;
        global_matter_component->defer_to_main_loop([this, mode]() { this->apply_mode_(mode); });
      });
  for (bool cooling : {false, true}) {
    uint32_t attribute_id = cooling ? attributes::OccupiedCoolingSetpoint::Id : attributes::OccupiedHeatingSetpoint::Id;
    global_matter_component->register_attribute_callback(
        this->endpoint_id(), Thermostat::Id, attribute_id, [this, cooling](const esp_matter_attr_val_t &value) {
          if (this->reporting_)
            return;
          int16_t setpoint = value.val.i16;
          global_matter_component->defer_to_main_loop(
              [this, cooling, setpoint]() { this->apply_setpoint_(cooling, setpoint); });
        });
  }
  this->climate_->add_on_state_callback([this](climate::Climate &) { this->push_(); });
  // Replaces the values that Matter stored before the restart.
  this->push_();
}

void MatterClimateMapping::apply_mode_(uint8_t system_mode) {
  auto traits = this->climate_->get_traits();
  Capabilities can = capabilities(traits);
  // Several ESPHome modes can look the same in Matter. Keep the current one.
  if (chip::to_underlying(to_system_mode(this->climate_->mode, can)) == system_mode)
    return;
  auto mode = to_climate_mode(system_mode, traits);
  if (mode.has_value())
    this->climate_->make_call().set_mode(*mode).perform();
  this->correct_later_();
}

void MatterClimateMapping::apply_setpoint_(bool cooling, int16_t value) {
  auto traits = this->climate_->get_traits();
  bool split = two_point(traits);
  float current = !split    ? this->climate_->target_temperature
                  : cooling ? this->climate_->target_temperature_high
                            : this->climate_->target_temperature_low;
  if (!std::isnan(current) && to_centi(to_celsius(traits, current)) == value)
    return;

  float target = from_celsius(traits, value / 100.0f);
  auto call = this->climate_->make_call();
  if (!split) {
    // There is one target, which both setpoints show.
    call.set_target_temperature(target);
  } else if (cooling) {
    call.set_target_temperature_high(target);
  } else {
    call.set_target_temperature_low(target);
  }
  call.perform();
  this->correct_later_();
}

// The climate may refuse or change a command without publishing anything.
void MatterClimateMapping::correct_later_() {
  global_matter_component->run_later(CLIMATE_SETTLE_TIME_MS, [this]() { this->push_(); });
}

void MatterClimateMapping::push_() {
  auto traits = this->climate_->get_traits();
  bool split = two_point(traits);
  this->system_mode_ = chip::to_underlying(to_system_mode(this->climate_->mode, capabilities(traits)));
  this->heating_ =
      to_celsius(traits, split ? this->climate_->target_temperature_low : this->climate_->target_temperature);
  this->cooling_ =
      to_celsius(traits, split ? this->climate_->target_temperature_high : this->climate_->target_temperature);
  this->local_temperature_ = traits.has_feature_flags(climate::CLIMATE_SUPPORTS_CURRENT_TEMPERATURE)
                                 ? to_celsius(traits, this->climate_->current_temperature)
                                 : NAN;
  // Work that is already scheduled picks up the new state.
  if (this->write_scheduled_.exchange(true))
    return;
  CHIP_ERROR err = chip::DeviceLayer::PlatformMgr().ScheduleWork(MatterClimateMapping::write_attributes,
                                                                 reinterpret_cast<intptr_t>(this));
  if (err != CHIP_NO_ERROR) {
    // The event queue of Matter is full.
    ESP_LOGV(TAG, "Retrying climate update of endpoint %u: %s", this->endpoint_id(), err.AsString());
    this->write_scheduled_ = false;
    global_matter_component->run_later(SCHEDULE_RETRY_MS, [this]() { this->push_(); });
  }
}

void MatterClimateMapping::write_attributes(intptr_t context) {
  auto *mapping = reinterpret_cast<MatterClimateMapping *>(context);
  // Must be cleared before reading the state, so a change after this point
  // schedules another write.
  mapping->write_scheduled_ = false;

  // esp-matter limits setpoints to its own default range. The climate may be
  // outside of that or of its own range, and Matter has to show that. Writes of
  // controllers are still checked against the limits of the cluster.
  if (!mapping->bounds_removed_) {
    mapping->bounds_removed_ = true;
    for (uint32_t attribute_id : {attributes::OccupiedHeatingSetpoint::Id, attributes::OccupiedCoolingSetpoint::Id}) {
      auto *attribute = esp_matter::attribute::get(mapping->endpoint_id(), Thermostat::Id, attribute_id);
      if (attribute != nullptr)
        esp_matter::attribute::add_bounds(attribute, esp_matter_int16(INT16_MIN), esp_matter_int16(INT16_MAX));
    }
  }

  // Changing one setpoint can make the cluster move the other one, which isn't
  // a command.
  mapping->reporting_ = true;
  auto traits = mapping->climate_->get_traits();
  Capabilities can = capabilities(traits);
  // Stored by Matter, so it is wrong after the modes of the climate changed.
  mapping->write_attribute_(attributes::ControlSequenceOfOperation::Id, esp_matter_enum8(control_sequence(can)));
  mapping->write_attribute_(attributes::SystemMode::Id, esp_matter_enum8(mapping->system_mode_));
  // A setpoint can't be null, so an unknown one keeps its value.
  float heating = mapping->heating_;
  if (can.heating && !std::isnan(heating))
    mapping->write_attribute_(attributes::OccupiedHeatingSetpoint::Id, esp_matter_int16(to_centi(heating)));
  float cooling = mapping->cooling_;
  if (can.cooling && !std::isnan(cooling))
    mapping->write_attribute_(attributes::OccupiedCoolingSetpoint::Id, esp_matter_int16(to_centi(cooling)));
  mapping->write_attribute_(attributes::LocalTemperature::Id, conversion::temperature(mapping->local_temperature_));
  mapping->reporting_ = false;
}

void MatterClimateMapping::write_attribute_(uint32_t attribute_id, esp_matter_attr_val_t value) {
  // Unlike update(), report() doesn't call the attribute callback.
  esp_err_t err = esp_matter::attribute::report(this->endpoint_id(), Thermostat::Id, attribute_id, &value);
  if (err != ESP_OK)
    ESP_LOGE(TAG, "Failed to report thermostat state of endpoint %u: %s", this->endpoint_id(), esp_err_to_name(err));
}

}  // namespace esphome::matter

#endif  // USE_MATTER && USE_CLIMATE

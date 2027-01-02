#include "esphome/core/defines.h"
#if defined(USE_MATTER) && defined(USE_BINARY_SENSOR)

#include "../matter_component.h"
#include "esphome/core/log.h"
#include "generic_switches.h"

#include <app/clusters/switch-server/CodegenIntegration.h>
#include <app/clusters/switch-server/SwitchCluster.h>
#include <platform/CHIPDeviceLayer.h>

static const char *const TAG = "matter";

namespace esphome::matter {

// How long a button must be held for a long press.
static constexpr uint32_t LONG_PRESS_TIME_MS = 500;
// How long after a release the next press still belongs to the same sequence.
static constexpr uint32_t MULTI_PRESS_WINDOW_MS = 400;
static constexpr uint32_t SCHEDULE_RETRY_MS = 50;
// The positions of a momentary switch.
static constexpr uint8_t RELEASED = 0;
static constexpr uint8_t PRESSED = 1;

void MatterComponent::register_generic_switch(binary_sensor::BinarySensor *sensor, uint16_t endpoint_id,
                                              uint8_t multi_press_max) {
  this->mappings_.push_back(new MatterGenericSwitchMapping(sensor, endpoint_id, multi_press_max));
}

MatterGenericSwitchMapping::MatterGenericSwitchMapping(binary_sensor::BinarySensor *sensor, uint16_t endpoint_id,
                                                       uint8_t multi_press_max)
    : MatterEndpointMappingBase(endpoint_id), sensor_(sensor), multi_press_max_(multi_press_max) {}

void MatterGenericSwitchMapping::initialize() {
  this->sensor_->add_on_state_callback([this](bool pressed) { this->on_state_(pressed); });
}

void MatterGenericSwitchMapping::on_state_(bool pressed) {
  // A release without a press happens when the button was held during boot.
  if (pressed == this->pressed_)
    return;
  this->pressed_ = pressed;
  uint32_t generation = ++this->generation_;

  if (pressed) {
    this->long_pressed_ = false;
    if (this->press_count_ <= this->multi_press_max_)
      this->press_count_++;
    this->emit_(Event::INITIAL_PRESS);
    if (this->press_count_ == 1) {
      // Only the first press of a sequence can be a long press.
      global_matter_component->run_later(LONG_PRESS_TIME_MS, [this, generation]() {
        if (generation != this->generation_)
          return;
        this->long_pressed_ = true;
        this->emit_(Event::LONG_PRESS);
      });
    } else if (this->press_count_ <= this->multi_press_max_) {
      this->emit_(Event::MULTI_PRESS_ONGOING, this->press_count_);
    }
    return;
  }

  if (this->long_pressed_) {
    // A long press ends the sequence without MultiPressComplete.
    this->press_count_ = 0;
    this->emit_(Event::LONG_RELEASE);
    return;
  }
  this->emit_(Event::SHORT_RELEASE);
  global_matter_component->run_later(MULTI_PRESS_WINDOW_MS, [this, generation]() {
    if (generation != this->generation_)
      return;
    // A count of 0 tells that there were more presses than MultiPressMax.
    this->emit_(Event::MULTI_PRESS_COMPLETE,
                this->press_count_ > this->multi_press_max_ ? 0 : this->press_count_);
    this->press_count_ = 0;
  });
}

void MatterGenericSwitchMapping::emit_(Event event, uint8_t count) {
  {
    LockGuard guard(this->queue_lock_);
    this->queue_.push_back({event, count});
  }
  this->schedule_();
}

void MatterGenericSwitchMapping::schedule_() {
  // Work that is already scheduled sends the whole queue.
  if (this->send_scheduled_.exchange(true))
    return;
  CHIP_ERROR err = chip::DeviceLayer::PlatformMgr().ScheduleWork(MatterGenericSwitchMapping::send_events,
                                                                 reinterpret_cast<intptr_t>(this));
  if (err != CHIP_NO_ERROR) {
    // The event queue of Matter is full.
    ESP_LOGV(TAG, "Retrying switch events of endpoint %u: %s", this->endpoint_id(), err.AsString());
    this->send_scheduled_ = false;
    global_matter_component->run_later(SCHEDULE_RETRY_MS, [this]() { this->schedule_(); });
  }
}

void MatterGenericSwitchMapping::send_events(intptr_t context) {
  auto *mapping = reinterpret_cast<MatterGenericSwitchMapping *>(context);
  // Must be cleared before taking the queue, so a later event schedules another send.
  mapping->send_scheduled_ = false;
  std::vector<QueuedEvent> events;
  {
    LockGuard guard(mapping->queue_lock_);
    events.swap(mapping->queue_);
  }

  auto *cluster = chip::app::Clusters::Switch::FindClusterOnEndpoint(mapping->endpoint_id());
  if (cluster == nullptr) {
    ESP_LOGE(TAG, "Endpoint %u has no Switch cluster", mapping->endpoint_id());
    return;
  }
  for (const auto &queued : events) {
    std::optional<chip::EventNumber> number;
    switch (queued.event) {
      case Event::INITIAL_PRESS:
        (void) cluster->SetCurrentPosition(PRESSED);
        number = cluster->OnInitialPress(PRESSED);
        break;
      case Event::LONG_PRESS:
        number = cluster->OnLongPress(PRESSED);
        break;
      case Event::SHORT_RELEASE:
        (void) cluster->SetCurrentPosition(RELEASED);
        number = cluster->OnShortRelease(PRESSED);
        break;
      case Event::LONG_RELEASE:
        (void) cluster->SetCurrentPosition(RELEASED);
        number = cluster->OnLongRelease(PRESSED);
        break;
      case Event::MULTI_PRESS_ONGOING:
        number = cluster->OnMultiPressOngoing(PRESSED, queued.count);
        break;
      case Event::MULTI_PRESS_COMPLETE:
        number = cluster->OnMultiPressComplete(PRESSED, queued.count);
        break;
    }
    if (!number.has_value())
      ESP_LOGE(TAG, "Failed to send a switch event of endpoint %u", mapping->endpoint_id());
  }
}

}  // namespace esphome::matter

#endif  // USE_MATTER && USE_BINARY_SENSOR

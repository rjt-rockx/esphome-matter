#include "esphome/core/defines.h"
#if defined(USE_MATTER) && defined(USE_MATTER_DOOR_LOCK)

#include <app/clusters/door-lock-server/door-lock-server.h>

// esp-matter refers to this callback but doesn't define it, so every firmware
// with a Door Lock cluster needs it, also without a lock entity.
void emberAfDoorLockClusterInitCallback(chip::EndpointId endpoint) { DoorLockServer::Instance().InitServer(endpoint); }

#ifdef USE_LOCK

#include "../matter_component.h"
#include "esphome/core/log.h"
#include "locks.h"

#include <app-common/zap-generated/attributes/Accessors.h>
#include <platform/CHIPDeviceLayer.h>

static const char *const TAG = "matter";

namespace esphome::matter {

static constexpr uint32_t SCHEDULE_RETRY_MS = 50;

void MatterComponent::register_lock(lock::Lock *lock, uint16_t endpoint_id) {
  this->mappings_.push_back(new MatterLockMapping(lock, endpoint_id));
}

MatterLockMapping::MatterLockMapping(lock::Lock *lock, uint16_t endpoint_id)
    : MatterEndpointMappingBase(endpoint_id), next_(first), lock_(lock) {
  first = this;
}

void MatterLockMapping::initialize() {
  this->lock_->add_on_state_callback([this](lock::LockState) { this->push_(); });
  // Only reports the state. Nothing is locked or unlocked after a restart.
  this->push_();
}

bool MatterLockMapping::command(uint16_t endpoint_id, bool lock) {
  for (auto *mapping = first; mapping != nullptr; mapping = mapping->next_) {
    if (mapping->endpoint_id() != endpoint_id)
      continue;
    // Passed on even if the lock already claims to be in that state.
    global_matter_component->defer_to_main_loop([mapping, lock]() {
      if (lock) {
        mapping->lock_->lock();
      } else {
        mapping->lock_->unlock();
      }
    });
    return true;
  }
  return false;
}

void MatterLockMapping::push_() {
  this->state_ = this->lock_->state;
  // Work that is already scheduled picks up the new state.
  if (this->write_scheduled_.exchange(true))
    return;
  CHIP_ERROR err = chip::DeviceLayer::PlatformMgr().ScheduleWork(MatterLockMapping::write_attribute,
                                                                 reinterpret_cast<intptr_t>(this));
  if (err != CHIP_NO_ERROR) {
    // The event queue of Matter is full.
    ESP_LOGV(TAG, "Retrying lock update of endpoint %u: %s", this->endpoint_id(), err.AsString());
    this->write_scheduled_ = false;
    global_matter_component->run_later(SCHEDULE_RETRY_MS, [this]() { this->push_(); });
  }
}

void MatterLockMapping::write_attribute(intptr_t context) {
  using namespace chip::app::Clusters::DoorLock;
  auto *mapping = reinterpret_cast<MatterLockMapping *>(context);
  // Must be cleared before reading the state, so a change after this point
  // schedules another write.
  mapping->write_scheduled_ = false;
  uint16_t endpoint_id = mapping->endpoint_id();

  DlLockState next;
  switch (mapping->state_.load()) {
    case lock::LOCK_STATE_NONE:
      Attributes::LockState::SetNull(endpoint_id);  // Unknown
      return;
    case lock::LOCK_STATE_LOCKED:
      next = DlLockState::kLocked;
      break;
    case lock::LOCK_STATE_UNLOCKED:
    case lock::LOCK_STATE_OPEN:
      next = DlLockState::kUnlocked;
      break;
    default:
      // Jammed, and the transitional states that Matter doesn't have.
      next = DlLockState::kNotFullyLocked;
      break;
  }

  chip::app::DataModel::Nullable<DlLockState> current;
  Attributes::LockState::Get(endpoint_id, current);
  if (current.IsNull()) {
    // The first known state: nothing operated the lock, so no event.
    DoorLockServer::Instance().SetLockState(endpoint_id, next);
  } else if (current.Value() != next) {
    // Also sends the LockOperation event.
    DoorLockServer::Instance().SetLockState(endpoint_id, next, OperationSourceEnum::kUnspecified);
  }
}

}  // namespace esphome::matter

// The Door Lock server rejects every command unless these are defined. Without
// PIN, user and credential features, it rejects a command that carries a PIN
// before it gets here.
bool emberAfPluginDoorLockOnDoorLockCommand(chip::EndpointId endpoint_id,
                                            const chip::app::DataModel::Nullable<chip::FabricIndex> &fabric_index,
                                            const chip::app::DataModel::Nullable<chip::NodeId> &node_id,
                                            const chip::Optional<chip::ByteSpan> &pin_code,
                                            chip::app::Clusters::DoorLock::OperationErrorEnum &err) {
  return esphome::matter::MatterLockMapping::command(endpoint_id, true);
}

bool emberAfPluginDoorLockOnDoorUnlockCommand(chip::EndpointId endpoint_id,
                                              const chip::app::DataModel::Nullable<chip::FabricIndex> &fabric_index,
                                              const chip::app::DataModel::Nullable<chip::NodeId> &node_id,
                                              const chip::Optional<chip::ByteSpan> &pin_code,
                                              chip::app::Clusters::DoorLock::OperationErrorEnum &err) {
  return esphome::matter::MatterLockMapping::command(endpoint_id, false);
}

#endif  // USE_LOCK
#endif  // USE_MATTER && USE_MATTER_DOOR_LOCK

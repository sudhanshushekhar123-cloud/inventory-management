<template>
  <div class="restocking">
    <div class="page-header">
      <h2>{{ t('restocking.title') }}</h2>
      <p>{{ t('restocking.description') }}</p>
    </div>

    <div class="card">
      <div class="card-header">
        <label for="restock-budget" class="card-title">{{ t('restocking.budgetLabel') }}</label>
        <span class="budget-value">{{ formatCurrency(budget, currentCurrency) }}</span>
      </div>
      <input
        id="restock-budget"
        v-model.number="budget"
        class="budget-slider"
        type="range"
        :min="BUDGET_MIN"
        :max="BUDGET_MAX"
        step="500"
        :disabled="submitting"
      />
      <div class="budget-scale">
        <span>{{ t('restocking.budgetMin') }}: {{ formatCurrency(BUDGET_MIN, currentCurrency) }}</span>
        <span>{{ t('restocking.budgetMax') }}: {{ formatCurrency(BUDGET_MAX, currentCurrency) }}</span>
      </div>
      <p class="filter-note">{{ t('restocking.filterNote') }}</p>
    </div>

    <div v-if="error" class="error" role="alert">{{ error }}</div>

    <div v-if="loading && !recommendations" class="loading">{{ t('common.loading') }}</div>
    <div v-else-if="recommendations">
      <div class="stats-grid">
        <div class="stat-card info">
          <div class="stat-label">{{ t('restocking.stats.budget') }}</div>
          <div class="stat-value">{{ formatCurrency(recommendations.budget, currentCurrency) }}</div>
        </div>
        <div class="stat-card success">
          <div class="stat-label">{{ t('restocking.stats.recommendedTotal') }}</div>
          <div class="stat-value">{{ formatCurrency(recommendations.total_cost, currentCurrency) }}</div>
        </div>
        <div class="stat-card warning">
          <div class="stat-label">{{ t('restocking.stats.remainingBudget') }}</div>
          <div class="stat-value">{{ formatCurrency(recommendations.remaining_budget, currentCurrency) }}</div>
        </div>
        <div class="stat-card">
          <div class="stat-label">{{ t('restocking.stats.itemsToRestock') }}</div>
          <div class="stat-value">{{ items.length }}</div>
        </div>
      </div>

      <div v-if="placedOrder" class="card confirmation" role="status">
        <h3 class="card-title">{{ t('restocking.successTitle') }}</h3>
        <p class="confirmation-body">{{ t('restocking.successBody', { id: placedOrder.id }) }}</p>
        <dl class="confirmation-details">
          <div>
            <dt>{{ t('restocking.orderId') }}</dt>
            <dd>{{ placedOrder.id }}</dd>
          </div>
          <div>
            <dt>{{ t('restocking.total') }}</dt>
            <dd>{{ formatCurrency(placedOrder.total_cost, currentCurrency) }}</dd>
          </div>
          <div>
            <dt>{{ t('restocking.leadTime') }}</dt>
            <dd>{{ formatDays(placedOrder.lead_time_days) }}</dd>
          </div>
          <div>
            <dt>{{ t('restocking.expectedDelivery') }}</dt>
            <dd>{{ formatDate(placedOrder.expected_delivery) }}</dd>
          </div>
        </dl>
        <router-link to="/orders" class="confirmation-link">{{ t('restocking.viewInOrders') }}</router-link>
      </div>

      <div class="card">
        <div class="card-header">
          <h3 class="card-title">{{ t('restocking.recommendations') }} ({{ items.length }})</h3>
          <button
            type="button"
            class="btn-primary"
            :disabled="!canPlaceOrder"
            @click="placeOrder"
          >
            {{ submitting ? t('restocking.placing') : t('restocking.placeOrder') }}
          </button>
        </div>

        <div v-if="submitError" class="error" role="alert">{{ submitError }}</div>

        <div v-if="items.length === 0" class="empty-state">{{ t('restocking.emptyState') }}</div>
        <div v-else class="table-container">
          <table>
            <thead>
              <tr>
                <th>{{ t('restocking.table.item') }}</th>
                <th>{{ t('restocking.table.sku') }}</th>
                <th>{{ t('restocking.table.trend') }}</th>
                <th class="num">{{ t('restocking.table.forecastQty') }}</th>
                <th class="num">{{ t('restocking.table.recommendedQty') }}</th>
                <th class="num">{{ t('restocking.table.unitCost') }}</th>
                <th class="num">{{ t('restocking.table.lineTotal') }}</th>
                <th class="num">{{ t('restocking.table.leadTime') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in items" :key="item.item_sku">
                <td><strong>{{ translateProductName(item.item_name) }}</strong></td>
                <td>{{ item.item_sku }}</td>
                <td>
                  <span :class="['badge', item.trend]">{{ t(`trends.${item.trend}`) }}</span>
                </td>
                <td class="num">{{ item.forecasted_demand.toLocaleString() }}</td>
                <td
                  :class="['num', { partial: isPartial(item) }]"
                  :title="isPartial(item) ? t('restocking.partialQty') : null"
                >
                  {{ item.recommended_quantity.toLocaleString() }}
                </td>
                <td class="num">{{ formatCurrencyWithDecimals(item.unit_cost, currentCurrency, 2) }}</td>
                <td class="num">{{ formatCurrency(item.line_total, currentCurrency) }}</td>
                <td class="num">{{ formatDays(item.lead_time_days) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import { api } from '../api'
import { useI18n } from '../composables/useI18n'
import { formatCurrency, formatCurrencyWithDecimals } from '../utils/currency'

const BUDGET_MIN = 0
// Full 30-day forecast for all items costs about $101,000 (see demand_forecasts.json),
// rounded up to the next $5,000 so the top of the slider always covers every item.
// Raise this if forecast quantities or unit costs grow.
const BUDGET_MAX = 105000
const DEBOUNCE_MS = 250

export default {
  name: 'Restocking',
  setup() {
    const { t, currentCurrency, currentLocale, translateProductName } = useI18n()

    // Budget is always held in USD; formatCurrency converts for display only
    const budget = ref(50000)
    const recommendations = ref(null)
    const loading = ref(true)
    const error = ref(null)

    const submitting = ref(false)
    const submitError = ref(null)
    const placedOrder = ref(null)

    const items = computed(() => (recommendations.value ? recommendations.value.items : []))

    // Block ordering while recommendations are stale (loading or debounce pending) so the
    // submitted items always match what the user sees. Also block a second click after a
    // successful order; moving the slider clears placedOrder and allows a new order.
    const canPlaceOrder = computed(() =>
      items.value.length > 0 && !loading.value && !submitting.value && !error.value && !placedOrder.value
    )

    // Prefer the server's explanation (FastAPI's `detail`) over Axios's generic message
    const errorText = (err) => {
      const detail = err.response && err.response.data && err.response.data.detail
      return typeof detail === 'string' ? detail : (err.message || '')
    }

    // Highlight rows where the budget forced a quantity below the forecast
    const isPartial = (item) => item.recommended_quantity < item.forecasted_demand

    const formatDays = (count) => t('restocking.days', { count })

    const formatDate = (dateString) => {
      const date = new Date(dateString)
      if (isNaN(date.getTime())) return '-'
      const locale = currentLocale.value === 'ja' ? 'ja-JP' : 'en-US'
      return date.toLocaleDateString(locale, { year: 'numeric', month: 'short', day: 'numeric' })
    }

    // Request counter: responses can arrive out of order when the slider moves quickly.
    // Only the response belonging to the most recent request may update state, so a slow
    // older response never overwrites a newer one.
    let requestCounter = 0
    let debounceTimer = null

    const loadRecommendations = async () => {
      const requestId = ++requestCounter
      loading.value = true
      error.value = null
      try {
        const data = await api.getRestockingRecommendations(budget.value)
        if (requestId !== requestCounter) return
        recommendations.value = data
      } catch (err) {
        if (requestId !== requestCounter) return
        error.value = t('restocking.loadErrorPrefix') + errorText(err)
        console.error('Failed to load recommendations:', err)
      } finally {
        // Only the latest request clears the flag; an older one finishing must not
        // re-enable the order button while a newer request is still in flight
        if (requestId === requestCounter) loading.value = false
      }
    }

    // Debounce: wait until the slider stops moving before hitting the API.
    // Loading is set immediately so the order button is disabled during the wait.
    watch(budget, () => {
      // Invalidate any in-flight request now, not when the debounced request starts:
      // otherwise an older response landing inside the debounce window would show the
      // previous budget's plan and re-enable Place Order.
      requestCounter++
      loading.value = true
      placedOrder.value = null
      submitError.value = null
      clearTimeout(debounceTimer)
      debounceTimer = setTimeout(loadRecommendations, DEBOUNCE_MS)
    })

    const placeOrder = async () => {
      if (!canPlaceOrder.value) return
      submitting.value = true
      submitError.value = null
      placedOrder.value = null
      try {
        placedOrder.value = await api.createRestockingOrder({
          // Use the budget the recommendations were computed for, not the live slider value
          budget: recommendations.value.budget,
          items: items.value.map(i => ({
            item_sku: i.item_sku,
            quantity: i.recommended_quantity
          }))
        })
      } catch (err) {
        submitError.value = t('restocking.orderErrorPrefix') + errorText(err)
        console.error('Failed to place order:', err)
      } finally {
        submitting.value = false
      }
    }

    onMounted(loadRecommendations)

    onUnmounted(() => {
      clearTimeout(debounceTimer)
      // Invalidate any in-flight request so it cannot touch state after unmount
      requestCounter++
    })

    return {
      t,
      currentCurrency,
      translateProductName,
      formatCurrency,
      formatCurrencyWithDecimals,
      BUDGET_MIN,
      BUDGET_MAX,
      budget,
      recommendations,
      items,
      loading,
      error,
      submitting,
      submitError,
      placedOrder,
      canPlaceOrder,
      isPartial,
      formatDays,
      formatDate,
      placeOrder
    }
  }
}
</script>

<style scoped>
.budget-value {
  font-size: 1.5rem;
  font-weight: 700;
  color: #2563eb;
  letter-spacing: -0.025em;
}

.budget-slider {
  width: 100%;
  accent-color: #2563eb;
  cursor: pointer;
  height: 1.5rem;
  border-radius: 4px;
}

.budget-slider:focus-visible {
  outline: 2px solid #2563eb;
  outline-offset: 3px;
}

.budget-scale {
  display: flex;
  justify-content: space-between;
  margin-top: 0.25rem;
  font-size: 0.813rem;
  color: #64748b;
}

.filter-note {
  margin-top: 0.875rem;
  font-size: 0.813rem;
  color: #64748b;
}

.btn-primary {
  background: #2563eb;
  color: white;
  border: none;
  border-radius: 8px;
  padding: 0.5rem 1.25rem;
  font-size: 0.875rem;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 0.15s ease, box-shadow 0.15s ease;
}

.btn-primary:hover:not(:disabled) {
  background: #1d4ed8;
}

.btn-primary:focus-visible {
  outline: none;
  box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.4);
}

.btn-primary:disabled {
  background: #cbd5e1;
  color: #64748b;
  cursor: not-allowed;
}

th.num,
td.num {
  text-align: right;
  font-variant-numeric: tabular-nums;
}

td.partial {
  background: #fff7ed;
  color: #92400e;
  font-weight: 700;
}

.empty-state {
  padding: 2rem 1rem;
  text-align: center;
  color: #64748b;
  font-size: 0.938rem;
}

.confirmation {
  border-color: #a7f3d0;
  background: #f0fdf4;
}

.confirmation-body {
  margin: 0.5rem 0 0.75rem;
  color: #334155;
  font-size: 0.938rem;
}

.confirmation-details {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 1rem;
  margin: 0 0 1rem;
}

.confirmation-details dt {
  font-size: 0.75rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: #64748b;
  margin-bottom: 0.25rem;
}

.confirmation-details dd {
  margin: 0;
  font-size: 1rem;
  font-weight: 600;
  color: #0f172a;
}

.confirmation-link {
  color: #2563eb;
  font-weight: 600;
  font-size: 0.875rem;
}

.confirmation-link:focus-visible {
  outline: 2px solid #2563eb;
  outline-offset: 2px;
  border-radius: 4px;
}
</style>

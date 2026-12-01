<template>
  <div class="reports">
    <div class="page-header">
      <h2>{{ t('reports.title') }}</h2>
      <p>{{ t('reports.description') }}</p>
    </div>

    <div v-if="loading" class="loading">{{ t('reports.loading') }}</div>
    <div v-else-if="error" class="error">{{ error }}</div>
    <div v-else-if="isEmpty" class="empty-state">{{ t('reports.noOrders') }}</div>
    <div v-else>
      <!-- Quarterly Performance -->
      <div class="card">
        <div class="card-header">
          <h3 class="card-title">{{ t('reports.sections.quarterly') }}</h3>
        </div>
        <div class="table-container">
          <table>
            <thead>
              <tr>
                <th>{{ t('reports.table.quarter') }}</th>
                <th>{{ t('reports.table.totalOrders') }}</th>
                <th>{{ t('reports.table.totalRevenue') }}</th>
                <th>{{ t('reports.table.avgOrderValue') }}</th>
                <th>{{ t('reports.table.fulfillmentRate') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="q in quarterlyData" :key="q.quarter">
                <td><strong>{{ q.quarter }}</strong></td>
                <td>{{ q.total_orders }}</td>
                <td>{{ money(q.total_revenue) }}</td>
                <td>{{ money(q.avg_order_value) }}</td>
                <td>
                  <span :class="getFulfillmentClass(q.fulfillment_rate)">
                    {{ q.fulfillment_rate }}%
                  </span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- Monthly Trends Chart -->
      <div class="card">
        <div class="card-header">
          <h3 class="card-title">{{ t('reports.sections.monthlyTrend') }}</h3>
        </div>
        <div class="chart-container">
          <div class="bar-chart">
            <div v-for="bar in barRows" :key="bar.month" class="bar-wrapper">
              <div class="bar-container">
                <div
                  class="bar"
                  :style="{ height: bar.height + 'px' }"
                  :title="bar.tooltip"
                ></div>
              </div>
              <div class="bar-label">{{ bar.label }}</div>
            </div>
          </div>
        </div>
      </div>

      <!-- Month-over-Month Comparison -->
      <div class="card">
        <div class="card-header">
          <h3 class="card-title">{{ t('reports.sections.monthOverMonth') }}</h3>
        </div>
        <div class="table-container">
          <table>
            <thead>
              <tr>
                <th>{{ t('reports.table.month') }}</th>
                <th>{{ t('reports.table.orders') }}</th>
                <th>{{ t('reports.table.revenue') }}</th>
                <th>{{ t('reports.table.change') }}</th>
                <th>{{ t('reports.table.growthRate') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in monthRows" :key="row.month">
                <td><strong>{{ row.label }}</strong></td>
                <td>{{ row.order_count }}</td>
                <td>{{ row.revenueDisplay }}</td>
                <td>
                  <span v-if="row.change !== null" :class="row.trendClass">{{ row.change }}</span>
                  <span v-else>-</span>
                </td>
                <td>
                  <span v-if="row.growthRate !== null" :class="row.trendClass">{{ row.growthRate }}</span>
                  <span v-else>-</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- Summary Stats -->
      <div class="stats-grid">
        <div class="stat-card">
          <div class="stat-label">{{ t('reports.stats.totalRevenue') }}</div>
          <div class="stat-value">{{ totalRevenueDisplay }}</div>
        </div>
        <div class="stat-card">
          <div class="stat-label">{{ t('reports.stats.avgMonthlyRevenue') }}</div>
          <div class="stat-value">{{ avgMonthlyRevenueDisplay }}</div>
        </div>
        <div class="stat-card">
          <div class="stat-label">{{ t('reports.stats.totalOrders') }}</div>
          <div class="stat-value">{{ totalOrders }}</div>
        </div>
        <div class="stat-card">
          <div class="stat-label">{{ t('reports.stats.bestQuarter') }}</div>
          <div class="stat-value">{{ bestQuarter }}</div>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import { api } from '../api'
import { useFilters } from '../composables/useFilters'
import { useI18n } from '../composables/useI18n'
import { formatCurrencyWithDecimals } from '../utils/currency'

// Height in px of the tallest bar; must match .bar-container height in the styles
const MAX_BAR_HEIGHT = 200

export default {
  name: 'Reports',
  setup() {
    const { t, currentLocale, currentCurrency } = useI18n()
    const {
      selectedPeriod,
      selectedLocation,
      selectedCategory,
      selectedStatus,
      getCurrentFilters
    } = useFilters()

    const loading = ref(true)
    const error = ref(null)
    const quarterlyData = ref([])
    const monthlyData = ref([])

    // Request counter: changing filters quickly starts overlapping requests that can resolve
    // out of order. Only the most recent request may update state, so a slow older response
    // never overwrites newer data (same approach as Restocking.vue).
    let requestCounter = 0

    const loadData = async () => {
      const requestId = ++requestCounter
      loading.value = true
      error.value = null
      try {
        const filters = getCurrentFilters()
        const [quarterly, monthly] = await Promise.all([
          api.getQuarterlyReports(filters),
          api.getMonthlyTrends(filters)
        ])
        if (requestId !== requestCounter) return
        quarterlyData.value = quarterly
        monthlyData.value = monthly
      } catch (err) {
        if (requestId !== requestCounter) return
        error.value = t('reports.loadErrorPrefix') + err.message
        console.error('Failed to load reports:', err)
      } finally {
        // Only the latest request clears the flag; an older one must not hide the
        // loading state while a newer request is still in flight
        if (requestId === requestCounter) loading.value = false
      }
    }

    // Reload whenever any global filter changes
    watch([selectedPeriod, selectedLocation, selectedCategory, selectedStatus], () => {
      loadData()
    })

    onMounted(() => {
      loadData()
    })

    onUnmounted(() => {
      // Invalidate any in-flight request so it cannot touch state after unmount
      requestCounter++
    })

    // Amounts arrive in USD; formatCurrencyWithDecimals converts to yen (whole yen) for ja
    const money = (amount) => formatCurrencyWithDecimals(amount, currentCurrency.value, 2)

    // Format "YYYY-MM" as a locale-aware month label ("Jan 2025" / "2025年1月").
    // Invalid input falls back to the raw string rather than showing "Invalid Date".
    const formatMonth = (monthStr) => {
      if (typeof monthStr !== 'string' || !/^\d{4}-(0[1-9]|1[0-2])$/.test(monthStr)) {
        return monthStr
      }
      const [year, month] = monthStr.split('-').map(Number)
      // Use UTC so the label never shifts to a neighbouring month in the local timezone
      const date = new Date(Date.UTC(year, month - 1, 1))
      if (isNaN(date.getTime())) return monthStr
      const locale = currentLocale.value === 'ja' ? 'ja-JP' : 'en-US'
      return new Intl.DateTimeFormat(locale, {
        year: 'numeric',
        month: 'short',
        timeZone: 'UTC'
      }).format(date)
    }

    const getFulfillmentClass = (rate) => {
      if (rate >= 90) return 'badge success'
      if (rate >= 75) return 'badge warning'
      return 'badge danger'
    }

    // Both lists are empty when no orders match the filters
    const isEmpty = computed(() => {
      return quarterlyData.value.length === 0 && monthlyData.value.length === 0
    })

    // Summary stats derived from the loaded (already filtered) data
    const totalRevenue = computed(() => {
      const sum = monthlyData.value.reduce((acc, m) => acc + m.revenue, 0)
      // Round to cents to drop floating-point noise from summing decimals
      return Math.round(sum * 100) / 100
    })

    const totalRevenueDisplay = computed(() => {
      return monthlyData.value.length > 0 ? money(totalRevenue.value) : '-'
    })

    const avgMonthlyRevenueDisplay = computed(() => {
      if (monthlyData.value.length === 0) return '-'
      return money(totalRevenue.value / monthlyData.value.length)
    })

    const totalOrders = computed(() => {
      return monthlyData.value.reduce((acc, m) => acc + m.order_count, 0)
    })

    // Quarter with the highest revenue; '-' when there is no revenue at all
    const bestQuarter = computed(() => {
      let best = null
      for (const q of quarterlyData.value) {
        if (q.total_revenue > 0 && (best === null || q.total_revenue > best.total_revenue)) {
          best = q
        }
      }
      return best ? best.quarter : '-'
    })

    // Computed once instead of rescanning all months for every bar
    const maxRevenue = computed(() => {
      return monthlyData.value.reduce((max, m) => Math.max(max, m.revenue), 0)
    })

    const barRows = computed(() => {
      return monthlyData.value.map(m => ({
        month: m.month,
        label: formatMonth(m.month),
        height: maxRevenue.value > 0 ? (m.revenue / maxRevenue.value) * MAX_BAR_HEIGHT : 0,
        tooltip: money(m.revenue)
      }))
    })

    // One row per month with change and growth computed once against the previous month
    const monthRows = computed(() => {
      return monthlyData.value.map((m, index) => {
        const row = {
          month: m.month,
          label: formatMonth(m.month),
          order_count: m.order_count,
          revenueDisplay: money(m.revenue),
          change: null,
          growthRate: null,
          trendClass: ''
        }
        if (index === 0) return row

        const previous = monthlyData.value[index - 1].revenue
        // Round to cents to avoid float artifacts such as 0.0000000001 showing as a change
        const diff = Math.round((m.revenue - previous) * 100) / 100

        if (diff > 0) {
          row.change = '+' + money(diff)
          row.trendClass = 'positive-change'
        } else if (diff < 0) {
          row.change = '-' + money(Math.abs(diff))
          row.trendClass = 'negative-change'
        } else {
          row.change = money(0)
        }

        // Growth is undefined when the previous month had no revenue
        if (previous === 0) {
          row.growthRate = t('reports.notAvailable')
        } else {
          const rate = (diff / previous) * 100
          row.growthRate = (rate > 0 ? '+' : '') + rate.toFixed(1) + '%'
        }
        return row
      })
    })

    return {
      t,
      loading,
      error,
      quarterlyData,
      isEmpty,
      totalRevenueDisplay,
      avgMonthlyRevenueDisplay,
      totalOrders,
      bestQuarter,
      barRows,
      monthRows,
      money,
      getFulfillmentClass
    }
  }
}
</script>

<style scoped>
.empty-state {
  padding: 3rem 1rem;
  text-align: center;
  color: #64748b;
  font-size: 0.938rem;
}

.chart-container {
  padding: 2rem 1rem;
  min-height: 300px;
}

.bar-chart {
  display: flex;
  align-items: flex-end;
  justify-content: space-around;
  height: 250px;
  gap: 0.5rem;
}

.bar-wrapper {
  display: flex;
  flex-direction: column;
  align-items: center;
  flex: 1;
  max-width: 80px;
}

.bar-container {
  height: 200px;
  display: flex;
  align-items: flex-end;
  width: 100%;
}

.bar {
  width: 100%;
  background: linear-gradient(to top, #3b82f6, #60a5fa);
  border-radius: 4px 4px 0 0;
  transition: all 0.3s;
  cursor: pointer;
}

.bar:hover {
  background: linear-gradient(to top, #2563eb, #3b82f6);
}

.bar-label {
  font-size: 0.75rem;
  color: #64748b;
  text-align: center;
  transform: rotate(-45deg);
  white-space: nowrap;
  margin-top: 1.5rem;
}

.positive-change {
  color: #16a34a;
  font-weight: 600;
}

.negative-change {
  color: #dc2626;
  font-weight: 600;
}
</style>

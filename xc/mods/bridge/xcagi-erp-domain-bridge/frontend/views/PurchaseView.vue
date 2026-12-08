<template>
  <div class="page-view" id="view-purchase">
    <div class="page-content">
      <div class="page-header">
        <h2>采购管理</h2>
        <div>
          <button class="btn btn-primary" @click="showOrderModal">新建采购订单</button>
        </div>
      </div>

      <div class="search-box">
        <select v-model="filterStatus" style="min-width:120px;" @change="loadOrders">
          <option value="">全部状态</option>
          <option value="draft">草稿</option>
          <option value="approved">已审核</option>
          <option value="partial">部分入库</option>
          <option value="completed">已完成</option>
          <option value="cancelled">已取消</option>
        </select>
        <select v-model="selectedSupplier" style="min-width:180px;" @change="loadOrders">
          <option value="">全部供应商</option>
          <option v-for="s in suppliers" :key="s.id" :value="s.id">{{ s.name }}</option>
        </select>
      </div>

      <div class="tabs">
        <button :class="{active: activeTab === 'orders'}" @click="activeTab = 'orders'">采购订单</button>
        <button :class="{active: activeTab === 'inbounds'}" @click="showInbounds()">采购入库</button>
        <button :class="{active: activeTab === 'suppliers'}" @click="activeTab = 'suppliers'">供应商</button>
      </div>

      <div v-if="activeTab === 'orders'" class="card">
        <p v-if="orderListError" role="alert" class="text-danger">订单读取失败：{{ orderListError }} <button type="button" class="btn btn-secondary" @click="loadOrders">重试</button></p>
        <div class="table-responsive">
          <table class="data-table">
            <thead>
              <tr>
                <th>订单号</th>
                <th>供应商</th>
                <th>订单日期</th>
                <th>交货日期</th>
                <th>总金额</th>
                <th>状态</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="order in orderLoading || orderListError ? [] : orders" :key="order.id">
                <td>{{ order.order_no }}</td>
                <td>{{ order.supplier_name }}</td>
                <td>{{ order.order_date }}</td>
                <td>{{ order.delivery_date || '-' }}</td>
                <td>¥{{ order.total_amount?.toFixed(2) || '0.00' }}</td>
                <td>
                  <span :class="'status-' + order.status">{{ getStatusText(order.status) }}</span>
                </td>
                <td>
                  <button class="btn btn-sm btn-secondary" @click="viewOrder(order)">查看</button>
                  <button class="btn btn-sm btn-secondary" @click="showInbounds(order)">查看入库回执</button>
                  <button v-if="order.status === 'draft'" class="btn btn-sm btn-primary" @click="editOrder(order)">编辑</button>
                  <button v-if="order.status === 'draft'" class="btn btn-sm btn-success" :disabled="approvingOrderId !== null || orderSaving" @click="approveOrder(order)">{{ approvingOrderId === order.id ? '审核中…' : '审核' }}</button>
                  <button v-if="['approved', 'partial'].includes(order.status)" class="btn btn-sm btn-success" @click="receiveOrder(order)">确认收货</button>
                </td>
              </tr>
              <tr v-if="orderLoading"><td colspan="7" class="text-center">加载采购订单中…</td></tr>
              <tr v-else-if="!orderListError && orders.length === 0"><td colspan="7" class="text-center">暂无订单数据</td></tr>
            </tbody>
          </table>
        </div>
      </div>

      <div v-if="activeTab === 'inbounds'" class="card">
        <p v-if="inboundOrder">采购订单 {{ inboundOrder.order_no }} 的入库回执
          <button class="btn btn-sm btn-secondary" @click="showInbounds()">显示全部入库单</button>
        </p>
        <p v-if="inboundError" role="alert">{{ inboundError }} <button @click="loadInbounds(inboundPage)">重试</button></p>
        <div class="table-responsive">
          <table class="data-table">
            <thead>
              <tr>
                <th>入库单号</th>
                <th>供应商</th>
                <th>入库日期</th>
                <th>总金额</th>
                <th>状态</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="inbound in inbounds" :key="inbound.id">
                <td>{{ inbound.inbound_no }}</td>
                <td>{{ inbound.supplier_name }}</td>
                <td>{{ inbound.inbound_date }}</td>
                <td>¥{{ inbound.total_amount?.toFixed(2) || '0.00' }}</td>
                <td>{{ inbound.status }}</td>
              </tr>
              <tr v-if="inboundLoading"><td colspan="5">正在读取入库回执…</td></tr>
              <tr v-else-if="!inboundError && inbounds.length === 0">
                <td colspan="5" class="text-center">暂无入库记录</td>
              </tr>
            </tbody>
          </table>
        </div>
        <nav v-if="!inboundLoading && !inboundError && (inboundPages > 1 || inboundPage > 1)" aria-label="入库回执分页">
          <button :disabled="inboundPage <= 1" @click="loadInbounds(inboundPage - 1)">上一页</button>
          第 {{ inboundPage }} 页
          <button :disabled="inboundPage >= inboundPages" @click="loadInbounds(inboundPage + 1)">下一页</button>
        </nav>
      </div>

      <div v-if="activeTab === 'suppliers'" class="card">
        <div class="page-header" style="padding:0;border:none;">
          <h4>供应商列表</h4>
          <button class="btn btn-primary btn-sm" @click="showSupplierModal">添加供应商</button>
        </div>
        <div class="table-responsive">
          <table class="data-table">
            <thead>
              <tr>
                <th>编码</th>
                <th>名称</th>
                <th>联系人</th>
                <th>电话</th>
                <th>评级</th>
                <th>状态</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="s in suppliers" :key="s.id">
                <td>{{ s.code }}</td>
                <td>{{ s.name }}</td>
                <td>{{ s.contact_person || '-' }}</td>
                <td>{{ s.contact_phone || '-' }}</td>
                <td>{{ '★'.repeat(s.rating || 3) }}</td>
                <td>{{ s.status === 'active' ? '正常' : '已删除' }}</td>
                <td>
                  <button class="btn btn-sm btn-secondary" @click="editSupplier(s)">编辑</button>
                </td>
              </tr>
              <tr v-if="suppliers.length === 0">
                <td colspan="7" class="text-center">暂无供应商数据</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <div v-if="showOrderModalFlag" class="modal active">
      <div class="modal-content" style="max-width:800px;">
        <div class="modal-header">{{ receiving ? '采购收货入库' : isEditOrder ? '编辑采购订单' : '新建采购订单' }}</div>
        <div class="modal-body">
          <div class="form-row">
            <div class="form-group">
              <label>供应商 *</label>
              <select v-model="orderForm.supplier_id" :disabled="receiving">
                <option value="">选择供应商</option>
                <option v-for="s in suppliers" :key="s.id" :value="s.id">{{ s.name }}</option>
              </select>
            </div>
            <div class="form-group">
              <label>订单日期</label>
              <input v-model="orderForm.order_date" type="date">
            </div>
            <div class="form-group">
              <label>交货日期</label>
              <input v-model="orderForm.delivery_date" type="date">
            </div>
          </div>
          <div v-if="receiving" class="form-group"><label>收货仓库 *</label><select v-model="receiveWarehouse"><option value="">选择仓库</option><option v-for="warehouse in warehouses" :key="warehouse.id" :value="warehouse.id">{{ warehouse.name }}</option></select><button class="btn btn-secondary" @click="createWarehouse">新建收货仓库</button></div>
          <div class="form-group">
            <label>订单明细</label>
            <table class="data-table">
              <thead>
                <tr>
                  <th>产品</th>
                  <th>数量</th>
                  <th>单价</th>
                  <th>金额</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(item, idx) in orderForm.items" :key="idx">
                  <td>
                    <select v-model="item.product_id" :disabled="receiving" @change="selectProduct(idx)">
                      <option value="">选择产品</option>
                      <option v-for="p in products" :key="p.id" :value="p.id">{{ p.name }}</option>
                    </select>
                  </td>
                  <td><input v-model.number="item.quantity" type="number" min="1" :max="receiving ? item.remaining_quantity : undefined" aria-label="数量" @input="calcItemAmount(idx)"></td>
                  <td><input v-model.number="item.unit_price" type="number" step="0.01" @input="calcItemAmount(idx)"></td>
                  <td>{{ item.amount?.toFixed(2) || '0.00' }}</td>
                  <td><button v-if="!receiving" class="btn btn-sm btn-danger" @click="removeOrderItem(idx)">删除</button></td>
                </tr>
              </tbody>
            </table>
            <button v-if="!receiving" class="btn btn-sm btn-secondary" @click="addOrderItem">+ 添加产品</button>
          </div>
          <div class="form-group">
            <label>备注</label>
            <input v-model="orderForm.remark" type="text">
          </div>
          <div class="form-total">
            总金额: ¥{{ orderForm.total_amount?.toFixed(2) || '0.00' }}
          </div>
        </div>
        <div class="modal-footer">
          <button class="btn btn-secondary" :disabled="orderSaving" @click="showOrderModalFlag = false">取消</button>
          <button class="btn btn-primary" :disabled="orderSaving" @click="saveOrder">{{ orderSaving ? '提交中…' : receiving ? '确认入库' : '保存' }}</button>
        </div>
      </div>
    </div>

    <div v-if="showSupplierModalFlag" class="modal active">
      <div class="modal-content">
        <div class="modal-header">{{ isEditSupplier ? '编辑供应商' : '添加供应商' }}</div>
        <div class="modal-body">
          <div class="form-group">
            <label>编码 *</label>
            <input v-model="supplierForm.code" type="text" placeholder="供应商编码">
          </div>
          <div class="form-group">
            <label>名称 *</label>
            <input v-model="supplierForm.name" type="text" placeholder="供应商名称">
          </div>
          <div class="form-group">
            <label>联系人</label>
            <input v-model="supplierForm.contact_person" type="text">
          </div>
          <div class="form-group">
            <label>电话</label>
            <input v-model="supplierForm.contact_phone" type="text">
          </div>
          <div class="form-group">
            <label>邮箱</label>
            <input v-model="supplierForm.contact_email" type="email">
          </div>
          <div class="form-group">
            <label>地址</label>
            <input v-model="supplierForm.address" type="text">
          </div>
          <div class="form-group">
            <label>评级</label>
            <select v-model="supplierForm.rating">
              <option :value="1">★</option>
              <option :value="2">★★</option>
              <option :value="3">★★★</option>
              <option :value="4">★★★★</option>
              <option :value="5">★★★★★</option>
            </select>
          </div>
          <div class="form-group">
            <label>备注</label>
            <input v-model="supplierForm.remark" type="text">
          </div>
        </div>
        <div class="modal-footer">
          <button class="btn btn-secondary" :disabled="supplierSaving" @click="showSupplierModalFlag = false">取消</button>
          <button class="btn btn-primary" :disabled="supplierSaving" @click="saveSupplier">{{ supplierSaving ? '提交中…' : '保存' }}</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
// 原超大 SFC 已拆分至 ./purchase/（composable + 独立 CSS）；
// 入口保持对外路径/默认导出/name 不变，仅做组装。
import { usePurchase } from './purchase/usePurchase'

export default {
  name: 'PurchaseView',
  setup() {
    return usePurchase()
  }
}
</script>

<style scoped src="./purchase/purchase.css"></style>

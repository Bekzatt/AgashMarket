"""Главное окно кассы: боковое меню + страницы (Корзина, Сауда, Склад, Товар қосу, Қарыздар, Расходы, Отчёт)."""
import logging

from PyQt5.QtCore import QEvent, Qt, QTimer
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import (QApplication, QCheckBox, QFormLayout, QGridLayout, QHBoxLayout, QLineEdit, QListWidget, QMainWindow,
                             QLabel, QMessageBox, QPushButton, QStackedWidget, QVBoxLayout, QWidget)

import config
from model import services
from model.notifier import notify
from model.services import DEBT, DEBT_PAY_TYPES, MIXED, PAYMENT_TYPES, is_ean13, money
from views.barcode import LabelDialog
from views.receipt import ReceiptDialog
from views.widgets import (Card, Column, DataTable, RowsModel, WrapLabel, ask, button, combo, date_edit,
                           format_datetime, label, number_box, rule, show_error)

log = logging.getLogger(__name__)


# ====================================================================== «Аралас»

class MixedSplit:
    """Строка формы «Из них Kaspi» для оплаты «Аралас»: Kaspi вводят, наличные = сумма − Kaspi."""

    def __init__(self, form: QFormLayout, total_box):
        self.total_box = total_box
        self.kaspi = number_box(0, 100_000_000, " ₸")
        self.cash = label("", "Muted")
        self.title = QLabel("Из них Kaspi")
        self.box = QWidget()
        box = QVBoxLayout(self.box)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)
        box.addWidget(self.kaspi)
        box.addWidget(self.cash)
        form.addRow(self.title, self.box)
        total_box.valueChanged.connect(self.update)
        self.kaspi.valueChanged.connect(self.update)
        self.show_for(None)

    def show_for(self, payment):
        self.active = payment == MIXED
        self.title.setVisible(self.active)
        self.box.setVisible(self.active)
        self.update()

    def set(self, kaspi):
        self.kaspi.setValue(kaspi or 0)

    def value(self):
        return self.kaspi.value() if self.active else None

    def update(self, *_):
        total, kaspi = self.total_box.value(), self.kaspi.value()
        if kaspi >= total and total:
            text, tone = "Kaspi не может быть больше всей суммы", "Warn"
        else:
            text, tone = f"Наличными: {money(total - kaspi)} ₸", "Muted"
        self.cash.setObjectName(tone)
        self.cash.style().unpolish(self.cash)
        self.cash.style().polish(self.cash)
        self.cash.setText(text)


# ====================================================================== база страницы

class BasePage(QWidget):
    title = ""
    columns = []
    has_search = True
    date_filter = None  # None | "today" | "all" — есть ли фильтр по дате и включён ли он по умолчанию
    empty_text = "Записей нет"
    search_hint = "Поиск по названию, покупателю, телефону"

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.seller = main.seller.name
        self.is_admin = main.is_admin
        columns = [c for c in self.columns if self.is_admin or not c.admin_only]
        self.model = RowsModel(columns, self.muted_if)

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 24)
        root.setSpacing(16)

        header = QHBoxLayout()
        header.addWidget(label(self.title, "PageTitle"), 0, Qt.AlignBottom)
        header.addStretch()
        self.summary = label("", "Total")
        header.addWidget(self.summary, 0, Qt.AlignBottom)
        root.addLayout(header)

        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.search = QLineEdit(placeholderText=self.search_hint)
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(340)
        self._search_timer = QTimer(self, singleShot=True, interval=300)
        self._search_timer.timeout.connect(self.refresh)
        self.search.textChanged.connect(self._search_timer.start)
        self.search.setVisible(self.has_search)
        bar.addWidget(self.search)
        if self.date_filter:
            self.day_check = QCheckBox("За дату")
            self.day_check.setChecked(self.date_filter == "today")
            self.day_edit = date_edit()
            self.day_edit.setEnabled(self.day_check.isChecked())
            self.day_check.toggled.connect(self.day_edit.setEnabled)
            self.day_check.toggled.connect(self.refresh)
            self.day_edit.dateChanged.connect(self.refresh)
            bar.addWidget(self.day_check)
            bar.addWidget(self.day_edit)
        bar.addStretch()
        for widget in self.bar_widgets():
            bar.addWidget(widget)
        bar.addWidget(button("Обновить", None, self.refresh))
        if self.has_search or self.date_filter:  # в корзине строка поиска не нужна
            root.addLayout(bar)

        body = QHBoxLayout()
        body.setSpacing(16)
        self.table = DataTable(self.model, self.empty_text)
        self.table.selectionModel().selectionChanged.connect(lambda *_: self.on_select(self.selected()))
        body.addWidget(self.table, 1)
        side = self.build_side()
        if side is not None:
            side.setFixedWidth(370)
            column = QVBoxLayout()  # карточка растёт вместе с содержимым, снизу пустое место
            column.addWidget(side)
            column.addStretch(1)
            body.addLayout(column)
        root.addLayout(body, 1)

    # --- переопределяется на страницах
    def fetch(self, search, day):
        raise NotImplementedError

    def build_side(self):
        return None

    def bar_widgets(self):
        return []

    def after_refresh(self, rows):
        pass

    def on_select(self, obj):
        pass

    def muted_if(self, obj):
        return False

    # --- общее
    def side_card(self, title) -> Card:
        card = Card()
        self.side_title = label(title, "FormTitle")
        card.body.addWidget(self.side_title)
        return card

    def current_day(self):
        if self.date_filter and self.day_check.isChecked():
            return self.day_edit.date().toPyDate()
        return None

    def selected(self):
        rows = self.table.selectionModel().selectedRows()
        return self.model.row_at(rows[0].row()) if rows else None

    def refresh(self):
        selected_id = getattr(self.selected(), "id", None)
        try:
            rows = self.fetch(self.search.text(), self.current_day())
        except Exception as ex:
            show_error(self, ex)
            return
        self.model.set_rows(rows)
        self.table.fit_columns()
        for i, row in enumerate(rows):
            if selected_id is not None and row.id == selected_id:
                self.table.selectRow(i)
                break
        self.on_select(self.selected())
        self.after_refresh(rows)

    def on_show(self):
        self.refresh()


# ====================================================================== Корзина

class CartPage(BasePage):
    title = "Корзина"
    has_search = False
    empty_text = ("Корзина пуста. Отсканируйте штрих-код товара или выберите товар справа "
                  "и нажмите «Добавить в корзину».")
    columns = [
        Column("Товар", lambda r: r.nameProduct),
        Column("Кол-во", lambda r: r.count, "int"),
        Column("Сумма", lambda r: r.summa, "money"),
        Column("Оплата", services.payment_label),
        Column("Покупатель", lambda r: r.nameCustomer),
        Column("Телефон", lambda r: r.phoneNumberCustomer),
    ]

    def __init__(self, main):
        self.editing = False
        self.last_receipt = None
        self._filling = False      # форму заполняет программа — сумму не пересчитываем
        self._price_pid = None     # для какого товара определена цена
        self._unit_price = None    # цена продажи 1 шт выбранного товара (None — неизвестна)
        super().__init__(main)

    def fetch(self, search, day):
        return services.list_cart(self.seller)

    def build_side(self):
        card = self.side_card("Добавить товар")
        self.scan = QLineEdit(placeholderText="Отсканируйте штрих-код")
        self.scan.setObjectName("Scan")
        self.scan.setClearButtonEnabled(True)
        self.scan.addAction(QIcon(str(config.BASE_DIR / "images" / "ui" / "barcode.svg")), QLineEdit.LeadingPosition)
        self.scan.returnPressed.connect(lambda: self.on_scan(self.scan.text()))
        card.body.addWidget(self.scan)
        self.scan_status = WrapLabel("", "Muted")
        self.scan_status.setVisible(False)
        card.body.addWidget(self.scan_status)
        card.body.addWidget(rule())
        self.hint = WrapLabel("Чтобы изменить позицию, выберите её в таблице.", "Muted")
        card.body.addWidget(self.hint)
        form = QFormLayout()
        form.setVerticalSpacing(10)
        self.product = combo(editable=True, placeholder="Начните вводить название")
        # если штрих-код отсканировали в поле «Товар» — обрабатываем как скан
        self.product.lineEdit().returnPressed.connect(self._product_enter)
        self.count = number_box(1, 1_000_000, " шт")
        self.summa = number_box(0, 100_000_000, " ₸")
        self.payment = combo(PAYMENT_TYPES)
        self.payment.currentTextChanged.connect(self._payment_changed)
        self.customer = QLineEdit(placeholderText="Необязательно")
        self.phone = QLineEdit(placeholderText="Необязательно")
        form.addRow("Товар", self.product)
        form.addRow("Количество", self.count)
        form.addRow("Сумма продажи", self.summa)
        form.addRow("Тип оплаты", self.payment)
        self.split = MixedSplit(form, self.summa)
        form.addRow("Покупатель", self.customer)
        form.addRow("Телефон", self.phone)
        card.body.addLayout(form)
        self.price_hint = WrapLabel("", "Muted")
        self.price_hint.setVisible(False)
        card.body.addWidget(self.price_hint)
        self.product.currentTextChanged.connect(self._product_changed)
        self.count.valueChanged.connect(self._count_changed)
        self.summa.valueChanged.connect(self._update_price_hint)
        self.submit_btn = button("Добавить в корзину", "primary", self.submit)
        card.body.addWidget(self.submit_btn)
        row = QHBoxLayout()
        self.cancel_btn = button("Отменить", None, self.table.clearSelection)
        self.remove_btn = button("Удалить из корзины", "danger", self.remove)
        row.addWidget(self.cancel_btn)
        row.addWidget(self.remove_btn)
        card.body.addLayout(row)
        card.body.addWidget(rule())
        self.checkout_btn = button("Оформить заказ", "primary", self.checkout)
        self.checkout_btn.setProperty("size", "large")
        card.body.addWidget(self.checkout_btn)
        self.last_receipt_btn = button("Показать последний чек", "link", self.show_last_receipt)
        self.last_receipt_btn.setVisible(False)
        card.body.addWidget(self.last_receipt_btn, 0, Qt.AlignHCenter)
        self._set_mode(False)
        # фокус на таблице: сканер «печатает» в таблицу — перенаправляем символы в поле сканера
        self.table.installEventFilter(self)
        return card

    def eventFilter(self, obj, event):
        if obj is self.table and event.type() == QEvent.KeyPress and event.text().isprintable() \
                and event.text() and not event.modifiers() & (Qt.ControlModifier | Qt.AltModifier):
            self.scan.setFocus()
            self.scan.insert(event.text())
            return True
        return super().eventFilter(obj, event)

    def _product_enter(self):
        text = self.product.currentText().strip()
        if text and self._product_id() is None and " " not in text:
            try:
                found = services.find_by_barcode(text)
            except Exception:
                found = None
            if found:
                self.product.setEditText("")
                self.on_scan(text)

    def _show_scan_status(self, text, tone="Muted"):
        self.scan_status.setObjectName(tone)
        self.scan_status.style().unpolish(self.scan_status)
        self.scan_status.style().polish(self.scan_status)
        self.scan_status.setText(text)
        self.scan_status.setVisible(bool(text))

    def on_scan(self, code):
        code = code.strip()
        self.scan.clear()
        if not code:
            return
        payment = self.payment.currentText()
        try:
            result = services.scan_to_cart(self.seller, code, payment, self.customer.text(), self.phone.text())
        except Exception as ex:
            QApplication.beep()
            self._show_scan_status("")
            show_error(self, ex)
            self.scan.setFocus()
            return
        if result.item is None:
            # цена не известна — выбираем товар в форме, сумму вводит продавец
            self.table.clearSelection()
            index = self.product.findData(result.product.id)
            if index < 0:
                self.product.addItem(result.product.name, result.product.id)
                index = self.product.count() - 1
            self.product.setCurrentIndex(index)
            self.product.lineEdit().setCursorPosition(0)
            self.count.setValue(1)
            self.summa.setValue(0)
            self._show_scan_status(f"Для «{result.product.name}» нет цены продажи. Введите сумму и нажмите "
                                   "«Добавить в корзину». Цену можно задать на «Складе».", "Warn")
            self.summa.setFocus()
            self.summa.selectAll()
            return
        item = result.item
        self._show_scan_status(f"+1  {item.nameProduct}  ·  {item.count} шт  ·  {money(item.summa)} ₸")
        self.table.clearSelection()
        self.refresh()
        for i, row in enumerate(self.model.rows):
            if row.id == item.id:
                self.table.scrollTo(self.model.index(i, 0))
                break
        self.scan.setFocus()

    # --- цена продажи: при выборе товара и смене количества сумма = цена × количество
    def _product_changed(self, *_):
        pid = self._product_id()
        if pid != self._price_pid:
            self._price_pid = pid
            try:
                self._unit_price = services.product_sale_price(pid)
            except Exception:
                self._unit_price = None
            if not self._filling and self._unit_price:
                self.summa.setValue(self._unit_price * self.count.value())
        self._update_price_hint()

    def _count_changed(self, count):
        if not self._filling and self._unit_price:
            self.summa.setValue(self._unit_price * count)
        self._update_price_hint()

    def _update_price_hint(self, *_):
        if self._price_pid is None:
            self.price_hint.setVisible(False)
            return
        if self._unit_price:
            full = self._unit_price * self.count.value()
            text = f"Цена: {money(self._unit_price)} ₸ × {self.count.value()} шт = {money(full)} ₸"
            diff = self.summa.value() - full
            if diff < 0:
                text += f"\nСкидка: {money(-diff)} ₸"
            elif diff > 0:
                text += f"\nДороже цены на {money(diff)} ₸"
            tone = "Warn" if diff else "Muted"
        else:
            text, tone = "Цена продажи не задана — введите сумму.", "Warn"
        self.price_hint.setObjectName(tone)
        self.price_hint.style().unpolish(self.price_hint)
        self.price_hint.style().polish(self.price_hint)
        self.price_hint.setText(text)
        self.price_hint.setVisible(True)

    def _payment_changed(self, text):
        self.split.show_for(text)
        hint = "Обязательно для «Қарыз»" if text == DEBT else "Необязательно"
        self.customer.setPlaceholderText(hint)
        self.phone.setPlaceholderText(hint)

    def _load_products(self):
        current = self.product.currentText()
        self._filling = True
        try:
            self._reload_products(current)
        finally:
            self._filling = False

    def _reload_products(self, current):
        self.product.clear()
        try:
            products = services.list_products(in_stock_only=True)
        except Exception as ex:
            show_error(self, ex)
            return
        for p in products:
            self.product.addItem(f"{p.name}  (остаток {p.quantity})", p.id)
        self.product.setCurrentIndex(self.product.findText(current) if current else -1)

    def _product_id(self):
        index = self.product.findText(self.product.currentText())
        return self.product.itemData(index) if index >= 0 else None

    def _clear_form(self):
        self._filling = True
        self.product.setCurrentIndex(-1)
        self.product.setEditText("")
        self.count.setValue(1)
        self.summa.setValue(0)
        self._filling = False
        # покупатель остаётся: при оформлении он запишется на все позиции заказа

    def _set_mode(self, editing):
        self.editing = editing
        self.side_title.setText("Изменить позицию" if editing else "Добавить товар")
        self.submit_btn.setText("Сохранить изменения" if editing else "Добавить в корзину")
        self.hint.setText("Измените поля и нажмите «Сохранить изменения»." if editing
                          else "Чтобы изменить позицию, выберите её в таблице.")
        self.cancel_btn.setVisible(editing)
        self.remove_btn.setVisible(editing)

    def on_show(self):
        self._load_products()
        self.refresh()
        self.scan.setFocus()

    def on_select(self, item):
        if item is None:
            if self.editing:
                self._clear_form()
            self._set_mode(False)
            return
        self._set_mode(True)
        self._filling = True
        index = self.product.findData(item.productId)
        if index < 0:  # товара уже нет в списке «в наличии» — добавим, чтобы можно было сохранить
            self.product.addItem(item.nameProduct, item.productId)
            index = self.product.count() - 1
        self.product.setCurrentIndex(index)
        self.product.lineEdit().setCursorPosition(0)
        self.count.setValue(item.count)
        self.summa.setValue(item.summa)
        self.payment.setCurrentText(item.paymentType)
        self.split.set(item.kaspiPart)
        self.customer.setText(item.nameCustomer or "")
        self.phone.setText(item.phoneNumberCustomer or "")
        self._filling = False
        self._update_price_hint()

    def after_refresh(self, rows):
        self.summary.setText(f"Итого: {money(sum(r.summa for r in rows))} ₸")
        self.checkout_btn.setEnabled(bool(rows))

    def submit(self):
        item = self.selected()
        args = (self._product_id(), self.count.value(), self.summa.value(),
                self.payment.currentText(), self.customer.text(), self.phone.text())
        try:
            if item:
                services.update_cart_item(self.seller, item.id, *args, kaspi_part=self.split.value())
            else:
                services.add_to_cart(self.seller, *args, kaspi_part=self.split.value())
        except Exception as ex:
            show_error(self, ex)
            return
        self.table.clearSelection()
        self._clear_form()
        self._show_scan_status("")
        self.refresh()
        self.scan.setFocus()

    def remove(self):
        item = self.selected()
        if not item:
            return
        try:
            services.remove_from_cart(self.seller, item.id)
        except Exception as ex:
            show_error(self, ex)
        self.table.clearSelection()
        self.refresh()

    def checkout(self):
        total = sum(r.summa for r in self.model.rows)
        if not ask(self, "Оформить заказ", f"Оформить заказ на {money(total)} ₸?"):
            return
        try:
            result = services.checkout(self.seller)
        except Exception as ex:
            show_error(self, ex)
            return
        text = "\n".join([f"🧾 Жаңа заказ — {self.seller}", *result.lines, f"Барлығы: {money(result.total)} ₸"])
        if result.debt_total:
            text += f"\nОның ішінде қарыз: {money(result.debt_total)} ₸"
        notify(text)
        self.table.clearSelection()
        self._clear_form()
        self.customer.clear()  # следующий заказ — новый покупатель
        self.phone.clear()
        self._show_scan_status("")
        self.on_show()
        self.last_receipt = result.receipt
        self.last_receipt_btn.setVisible(True)
        self.show_last_receipt()

    def show_last_receipt(self):
        if self.last_receipt:
            ReceiptDialog(self.last_receipt, self).exec_()


# ====================================================================== Заказы

class OrdersPage(BasePage):
    title = "Сауда"
    date_filter = "today"
    empty_text = "За эту дату заказов нет. Снимите галочку «За дату», чтобы увидеть все."
    columns = [
        Column("Дата", lambda r: r.createAt, "datetime"),
        Column("Товар", lambda r: r.nameProduct),
        Column("Кол-во", lambda r: r.count, "int"),
        Column("Сумма", lambda r: r.summa, "money"),
        Column("Себест.", lambda r: r.sysprice, "money", admin_only=True),
        Column("Оплата", services.payment_label),
        Column("Покупатель", lambda r: r.nameCustomer),
        Column("Телефон", lambda r: r.phoneNumberCustomer),
        Column("Продавец", lambda r: r.fioSeller),
    ]

    def fetch(self, search, day):
        return services.list_orders(search, day)

    def bar_widgets(self):
        self.receipt_btn = button("Чек", None, self.show_receipt)
        self.receipt_btn.setToolTip("Показать и распечатать чек выбранного заказа")
        self.receipt_btn.setEnabled(False)
        return [self.receipt_btn]

    def on_select(self, order):
        self.receipt_btn.setEnabled(order is not None)

    def show_receipt(self):
        order = self.selected()
        if not order:
            return
        try:
            receipt = services.receipt_for(order.fioSeller, order.createAt, bool(order.isDebtPayment))
        except Exception as ex:
            show_error(self, ex)
            return
        ReceiptDialog(receipt, self).exec_()

    def after_refresh(self, rows):
        self.summary.setText(f"{len(rows)} шт · {money(sum(r.summa for r in rows))} ₸")


# ====================================================================== Склад

class StockPage(BasePage):
    title = "Склад"
    empty_text = "Склад пуст. Товары появляются здесь после «Товар қосу»."
    search_hint = "Поиск по названию или штрих-коду"
    columns = [
        Column("Название", lambda r: r.name, min_width=190),
        Column("Остаток", lambda r: r.quantity, "int"),
        Column("Цена закуп.", lambda r: r.price, "money", admin_only=True),
        Column("Цена прод.", lambda r: r.salePrice, "money"),
        Column("Штрих-код", lambda r: r.barcode, min_width=128),
        Column("Описание", lambda r: r.description),  # кто и когда обновил — в карточке справа
    ]

    def muted_if(self, obj):
        return (obj.quantity or 0) <= 0

    def fetch(self, search, day):
        return services.list_products(search)

    def after_refresh(self, rows):
        if self.is_admin:
            worth = sum((r.quantity or 0) * (r.price or 0) for r in rows)
            self.summary.setText(f"{len(rows)} товаров · {money(worth)} ₸")
        else:
            self.summary.setText(f"{len(rows)} товаров")

    def build_side(self):
        if not self.is_admin:
            return None  # продавец только смотрит остатки
        card = self.side_card("Изменить товар")
        self.selected_name = WrapLabel("Выберите товар в таблице", "Muted")
        card.body.addWidget(self.selected_name)
        form = QFormLayout()
        form.setVerticalSpacing(10)
        self.quantity = number_box(0, 1_000_000, " шт")
        self.price = number_box(0, 100_000_000, " ₸")
        self.sale_price = number_box(0, 100_000_000, " ₸")
        self.sale_price.setSpecialValueText("не задана")
        self.sale_price.setToolTip("Цена за 1 шт, которую ставит сканер в корзине. "
                                   "Если не задана — берётся цена из последней продажи.")
        self.barcode = QLineEdit(placeholderText="Отсканируйте или введите")
        self.barcode.setClearButtonEnabled(True)
        self.description = QLineEdit()
        form.addRow("Остаток", self.quantity)
        form.addRow("Цена закуп.", self.price)
        form.addRow("Цена продажи", self.sale_price)
        form.addRow("Штрих-код", self.barcode)
        form.addRow("Описание", self.description)
        card.body.addLayout(form)
        self.save_btn = button("Сохранить изменения", "primary", self.save)
        card.body.addWidget(self.save_btn)
        row = QHBoxLayout()
        self.make_code_btn = button("Создать свой код", None, self.make_code)
        self.make_code_btn.setToolTip("Для товара без заводского штрих-кода: касса создаст код, "
                                      "который можно напечатать на этикетке")
        self.labels_btn = button("Печать этикеток", None, self.print_labels)
        row.addWidget(self.make_code_btn)
        row.addWidget(self.labels_btn)
        card.body.addLayout(row)
        self.delete_btn = button("Удалить товар", "danger", self.delete)
        self.delete_btn.setToolTip("Убрать товар со склада. Продажи, долги и история прихода сохраняются.")
        card.body.addWidget(self.delete_btn)
        card.body.addWidget(label("Новый товар добавляется через «Товар қосу».", "Muted"))
        return card

    def on_select(self, obj):
        if not self.is_admin:
            return
        for w in (self.quantity, self.price, self.sale_price, self.barcode, self.description, self.save_btn,
                  self.delete_btn):
            w.setEnabled(obj is not None)
        self.make_code_btn.setEnabled(obj is not None and not obj.barcode)
        printable = obj is not None and is_ean13(obj.barcode or "")
        self.labels_btn.setEnabled(printable)
        self.labels_btn.setToolTip("" if printable or obj is None or not obj.barcode
                                   else "Печать — только для кодов EAN-13 (13 цифр). "
                                        "У заводского товара код уже есть на упаковке.")
        if obj is None:
            self.selected_name.setText("Выберите товар в таблице")
            return
        updated = format_datetime(obj.updateAt or "")
        self.selected_name.setText(f"{obj.name}\nОбновил: {obj.updatedBy}, {updated}" if obj.updatedBy
                                   else obj.name)
        self.quantity.setValue(obj.quantity or 0)
        self.price.setValue(obj.price or 0)
        self.sale_price.setValue(obj.salePrice or 0)
        self.barcode.setText(obj.barcode or "")
        self.description.setText(obj.description or "")

    def make_code(self):
        obj = self.selected()
        if not obj:
            return
        try:
            product = services.generate_barcode(self.seller, obj.id)
        except Exception as ex:
            show_error(self, ex)
            return
        self.refresh()
        LabelDialog(product, self).exec_()

    def print_labels(self):
        obj = self.selected()
        if obj and is_ean13(obj.barcode or ""):
            LabelDialog(obj, self).exec_()

    def save(self):
        obj = self.selected()
        if not obj or not ask(self, "Изменить товар", f"Сохранить изменения для «{obj.name}»?"):
            return
        try:
            product, (old_qty, old_price) = services.update_product(
                self.seller, obj.id, self.quantity.value(), self.price.value(), self.description.text(),
                sale_price=self.sale_price.value(), barcode=self.barcode.text())
        except Exception as ex:
            show_error(self, ex)
            return
        notify(f"✏️ Склад өзгертілді — {self.seller}\n{product.name}: қалдық {old_qty} → {product.quantity}, "
               f"баға {money(old_price)} → {money(product.price)}")
        self.refresh()

    def delete(self):
        obj = self.selected()
        if not obj or not ask(self, "Удалить товар",
                              f"Удалить «{obj.name}» со склада (остаток {obj.quantity or 0} шт)?\n"
                              "Продажи, долги и история прихода останутся."):
            return
        try:
            product = services.delete_product(self.seller, obj.id)
        except Exception as ex:
            show_error(self, ex)
            return
        notify(f"🗑 Склад: «{product.name}» жойылды (қалдық {product.quantity or 0}) — {self.seller}")
        self.table.clearSelection()
        self.refresh()


# ====================================================================== Приход

class ReceivePage(BasePage):
    title = "Товар қосу"
    date_filter = "all"
    empty_text = "Приходов нет. Заполните форму справа, чтобы добавить товар на склад."
    columns = [
        Column("Дата", lambda r: r.createAt, "datetime"),
        Column("Название", lambda r: r.name),
        Column("Кол-во", lambda r: r.quantity, "int"),
        Column("Цена закуп.", lambda r: r.price, "money", admin_only=True),
        Column("Описание", lambda r: r.description),
        Column("Принял", lambda r: r.createdBy),
    ]

    def fetch(self, search, day):
        return services.list_receipts(search, day)

    def build_side(self):
        card = self.side_card("Новый приход")
        form = QFormLayout()
        form.setVerticalSpacing(10)
        self.barcode = QLineEdit(placeholderText="Необязательно — отсканируйте")
        self.barcode.setClearButtonEnabled(True)
        self.barcode.returnPressed.connect(self._barcode_entered)
        self.name = combo(editable=True, placeholder="Новое или существующее название")
        self.name.currentTextChanged.connect(self._name_changed)
        self.name.lineEdit().returnPressed.connect(self._name_enter)
        self.quantity = number_box(1, 1_000_000, " шт")
        self.price = number_box(0, 100_000_000, " ₸")
        self.description = QLineEdit(placeholderText="Необязательно")
        form.addRow("Штрих-код", self.barcode)
        form.addRow("Название", self.name)
        form.addRow("Количество", self.quantity)
        form.addRow("Цена закуп.", self.price)
        form.addRow("Описание", self.description)
        card.body.addLayout(form)
        self.stock_hint = label("", "Muted")
        card.body.addWidget(self.stock_hint)
        card.body.addWidget(button("Добавить на склад", "primary", self.add))
        self.delete_btn = button("Удалить выбранную запись", "danger", self.delete_selected)
        self.delete_btn.setVisible(False)
        card.body.addWidget(self.delete_btn)
        return card

    def bar_widgets(self):
        if not self.is_admin:
            return []
        self.clear_btn = button("Очистить историю", "danger", self.clear_shown)
        self.clear_btn.setToolTip("Удалить из истории все записи, которые сейчас показаны (с учётом поиска и даты)")
        return [self.clear_btn]

    def on_select(self, obj):
        if hasattr(self, "delete_btn"):
            self.delete_btn.setVisible(self.is_admin and obj is not None)

    def after_refresh(self, rows):
        if self.is_admin:
            self.clear_btn.setEnabled(bool(rows))

    def _delete(self, rows, question):
        if not rows or not ask(self, "Очистить историю", question + "\nОстаток на складе не изменится."):
            return
        try:
            count = services.delete_receipts(self.seller, [r.id for r in rows])
        except Exception as ex:
            show_error(self, ex)
            return
        notify(f"🗑 Приход тарихы тазаланды — {self.seller}: {count} жазба")
        self.table.clearSelection()
        self.refresh()

    def delete_selected(self):
        row = self.selected()
        if row:
            self._delete([row], f"Удалить запись «{row.name}» ({row.quantity} шт) из истории прихода?")

    def clear_shown(self):
        rows = list(self.model.rows)
        filtered = bool(self.search.text().strip()) or self.current_day() is not None
        what = "показанные записи" if filtered else "всю историю прихода"
        self._delete(rows, f"Удалить {what} ({len(rows)} шт.)?")

    def _barcode_entered(self):
        """Скан в поле «Штрих-код»: известный товар — подставляем название, новый — вводят название."""
        try:
            product = services.find_by_barcode(self.barcode.text())
        except Exception as ex:
            show_error(self, ex)
            return
        if product:
            self.name.setEditText(product.name)
            self.quantity.setFocus()
            self.quantity.selectAll()
        else:
            self.stock_hint.setText("Новый штрих-код. Введите название — код запишется этому товару.")
            self.name.setFocus()

    def _name_enter(self):
        """Если штрих-код отсканировали в поле «Название» — переносим его в поле «Штрих-код»."""
        text = self.name.currentText().strip()
        if text and " " not in text and len(text) >= 8 and text.isalnum() and not services.find_product(text):
            self.name.setEditText("")
            self.barcode.setText(text)
            self._barcode_entered()

    def _name_changed(self, text):
        try:
            product = services.find_product(text) if text.strip() else None
        except Exception:
            product = None
        if product:
            hint = f"Есть на складе: {product.quantity or 0} шт. Количество прибавится."
            if self.is_admin:
                self.price.setValue(product.price or 0)
            else:
                # закупочную цену продавцу не показываем: 0 — цена не изменится
                self.price.setValue(0)
                hint += "\nЦену закупа можно не указывать — останется прежняя."
            self.stock_hint.setText(hint)
            self.description.setPlaceholderText(product.description or "Необязательно")
        else:
            self.stock_hint.setText("Новый товар будет создан на складе." if text.strip() else "")
            self.description.setPlaceholderText("Необязательно")

    def on_show(self):
        current = self.name.currentText()
        self.name.blockSignals(True)
        self.name.clear()
        try:
            self.name.addItems(services.product_names())
        except Exception as ex:
            show_error(self, ex)
        self.name.setEditText(current)
        self.name.blockSignals(False)
        self.refresh()

    def add(self):
        name = self.name.currentText().strip()
        try:
            product = services.receive_product(self.seller, name, self.quantity.value(),
                                               self.price.value(), self.description.text(), self.barcode.text())
        except Exception as ex:
            show_error(self, ex)
            return
        notify(f"📥 Приход — {self.seller}\n{product.name}: +{self.quantity.value()} шт "
               f"по {money(product.price or 0)} ₸ (қалдық {product.quantity})")
        self.name.setEditText("")
        self.barcode.clear()
        self.quantity.setValue(1)
        self.price.setValue(0)
        self.description.clear()
        self.on_show()
        self.barcode.setFocus()


# ====================================================================== Долги

class DebtsPage(BasePage):
    title = "Қарыздар"
    empty_text = "Долгов нет."
    columns = [
        Column("Дата", lambda r: r.createAt, "datetime"),
        Column("Покупатель", lambda r: r.nameCustomer),
        Column("Телефон", lambda r: r.phoneNumberCustomer),
        Column("Товар", lambda r: r.nameProduct),
        Column("Кол-во", lambda r: r.count, "int"),
        Column("Долг", lambda r: r.summa, "money"),
        Column("Продавец", lambda r: r.fioSeller),
    ]

    def fetch(self, search, day):
        return services.list_debts(search)

    def after_refresh(self, rows):
        self.summary.setText(f"Всего: {money(sum(r.summa for r in rows))} ₸")

    def build_side(self):
        card = self.side_card("Оплата долга")
        self.info = WrapLabel("Выберите долг в таблице", "Muted")
        card.body.addWidget(self.info)
        form = QFormLayout()
        form.setVerticalSpacing(10)
        self.amount = number_box(0, 100_000_000, " ₸")
        self.method = combo(DEBT_PAY_TYPES)
        form.addRow("Сумма оплаты", self.amount)
        form.addRow("Как оплачено", self.method)
        self.split = MixedSplit(form, self.amount)
        self.method.currentTextChanged.connect(self.split.show_for)
        card.body.addLayout(form)
        row = QHBoxLayout()
        self.full_btn = button("Вся сумма", None, lambda: self.amount.setValue(self.selected().summa))
        self.pay_btn = button("Принять оплату", "primary", self.pay)
        row.addWidget(self.full_btn)
        row.addWidget(self.pay_btn)
        card.body.addLayout(row)
        return card

    def on_select(self, obj):
        for w in (self.amount, self.method, self.full_btn, self.pay_btn):
            w.setEnabled(obj is not None)
        if obj is None:
            self.info.setText("Выберите долг в таблице")
            return
        self.info.setText(f"{obj.nameCustomer} ({obj.phoneNumberCustomer})\n"
                          f"{obj.nameProduct} × {obj.count}\nОстаток долга: {money(obj.summa)} ₸")
        self.amount.setMaximum(obj.summa)
        self.amount.setValue(obj.summa)

    def pay(self):
        debt = self.selected()
        amount = self.amount.value()
        method = self.method.currentText()
        kaspi = self.split.value()
        try:
            services.mixed_split(method, amount, kaspi)  # проверить до вопроса «Принять?»
        except Exception as ex:
            show_error(self, ex)
            return
        how = services.payment_text(method, amount, kaspi)
        if not debt or not ask(self, "Оплата долга",
                               f"Принять {money(amount)} ₸ ({how}) от {debt.nameCustomer}?"):
            return
        try:
            remaining = services.pay_debt(self.seller, debt.id, amount, method, kaspi)
        except Exception as ex:
            show_error(self, ex)
            return
        self.split.set(0)
        notify(f"💳 Қарыз өтелді — {self.seller}\n{debt.nameCustomer}: {money(amount)} ₸ ({how}), "
               f"қалды {money(remaining)} ₸")
        msg = "Долг полностью погашен" if remaining == 0 else f"Оплата принята. Остаток: {money(remaining)} ₸"
        QMessageBox.information(self, "Готово", msg)
        self.refresh()


# ====================================================================== Расходы

class ExpensesPage(BasePage):
    title = "Расходы"
    date_filter = "today"
    empty_text = "За эту дату расходов нет."
    columns = [
        Column("Дата", lambda r: r.createAt, "datetime"),
        Column("Название", lambda r: r.name),
        Column("Сумма", lambda r: r.summa, "money"),
        Column("Описание", lambda r: r.description),
        Column("Кто", lambda r: r.createdBy),
    ]

    def fetch(self, search, day):
        return services.list_expenses(search, day)

    def after_refresh(self, rows):
        self.summary.setText(f"Итого: {money(sum(r.summa for r in rows))} ₸")

    def build_side(self):
        card = self.side_card("Новый расход")
        self.hint = WrapLabel("Чтобы изменить или удалить расход, выберите его в таблице.", "Muted")
        card.body.addWidget(self.hint)
        form = QFormLayout()
        form.setVerticalSpacing(10)
        self.name = QLineEdit(placeholderText="Например: аренда, доставка")
        self.amount = number_box(0, 100_000_000, " ₸")
        self.description = QLineEdit(placeholderText="Необязательно")
        form.addRow("Название", self.name)
        form.addRow("Сумма", self.amount)
        form.addRow("Описание", self.description)
        card.body.addLayout(form)
        self.save_btn = button("Добавить расход", "primary", self.save)
        card.body.addWidget(self.save_btn)
        row = QHBoxLayout()
        self.cancel_btn = button("Отменить", None, self.table.clearSelection)
        row.addWidget(self.cancel_btn)
        self.delete_btn = button("Удалить", "danger", self.delete)
        row.addWidget(self.delete_btn)
        card.body.addLayout(row)
        return card

    def on_select(self, obj):
        if not self.is_admin:
            obj = None  # продавец только добавляет расходы
        for w in (self.delete_btn, self.cancel_btn):
            w.setVisible(obj is not None)
        if obj:
            hint = "Измените поля и нажмите «Сохранить изменения»."
        elif self.is_admin:
            hint = "Чтобы изменить или удалить расход, выберите его в таблице."
        else:
            hint = "Изменить или удалить расход может администратор."
        self.hint.setText(hint)
        self.save_btn.setText("Сохранить изменения" if obj else "Добавить расход")
        self.side_title.setText("Изменить расход" if obj else "Новый расход")
        self.name.setText(obj.name if obj else "")
        self.amount.setValue(obj.summa if obj else 0)
        self.description.setText((obj.description or "") if obj else "")

    def save(self):
        obj = self.selected() if self.is_admin else None
        try:
            expense = services.save_expense(self.seller, obj.id if obj else None, self.name.text(),
                                            self.amount.value(), self.description.text())
        except Exception as ex:
            show_error(self, ex)
            return
        action = "өзгертілді" if obj else "қосылды"
        notify(f"💸 Шығын {action} — {self.seller}\n{expense.name}: {money(expense.summa)} ₸")
        self.table.clearSelection()
        self.refresh()

    def delete(self):
        obj = self.selected()
        if not obj or not ask(self, "Удалить расход", f"Удалить «{obj.name}» на {money(obj.summa)} ₸?"):
            return
        try:
            services.delete_expense(self.seller, obj.id)
        except Exception as ex:
            show_error(self, ex)
            return
        notify(f"🗑 Шығын өшірілді — {self.seller}\n{obj.name}: {money(obj.summa)} ₸")
        self.refresh()


# ====================================================================== Отчёт

class StatCard(Card):
    def __init__(self, title):
        super().__init__()
        self.body.addWidget(label(title, "StatTitle"))
        self.value = label("0 ₸", "StatValue")
        self.body.addWidget(self.value)

    def set(self, amount, tone=None):
        self.value.setText(f"{money(amount)} ₸")
        self.value.setProperty("tone", tone or "")
        self.value.style().unpolish(self.value)
        self.value.style().polish(self.value)


class ReportPage(QWidget):
    ADMIN_ONLY = ("net", "cost")  # прибыль и себестоимость продавцу не показываем

    def __init__(self, main):
        super().__init__()
        self.is_admin = main.is_admin
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 24)
        root.setSpacing(16)
        header = QHBoxLayout()
        header.setSpacing(10)
        header.addWidget(label("Отчёт за день", "PageTitle"))
        header.addStretch()
        self.day = date_edit()
        self.day.dateChanged.connect(self.on_show)
        header.addWidget(self.day)
        header.addWidget(button("Отправить в Telegram", "primary", self.send))
        root.addLayout(header)

        names = [("net", "Таза пайда"), ("revenue", "Бүгінгі сауда"), ("cost", "Себестоимость"),
                 ("expenses", "Расходы"), ("cash", "Наличка"), ("kaspi", "Kaspi"), ("mixed", "Аралас"),
                 ("paid", "Төленген қарыздар"), ("new_debts", "Бүгінгі қарыздар"), ("debts_total", "Общ қарыз")]
        if not self.is_admin:
            names = [n for n in names if n[0] not in self.ADMIN_ONLY]
        self.cards = {}
        self.grid = grid = QGridLayout()
        grid.setSpacing(14)
        for key, title in names:
            self.cards[key] = StatCard(title)
        self._layout_cards(hidden={"mixed"})
        for col in range(4):
            grid.setColumnStretch(col, 1)
        root.addLayout(grid)
        root.addStretch()
        self.report = None

    def _layout_cards(self, hidden=()):
        """Раскладываем карточки по 4 в ряд без пустых мест; hidden — какие не показывать."""
        for card in self.cards.values():
            self.grid.removeWidget(card)
        visible = [card for key, card in self.cards.items() if key not in hidden]
        for i, card in enumerate(visible):
            self.grid.addWidget(card, i // 4, i % 4)
        for key, card in self.cards.items():
            card.setVisible(key not in hidden)

    def on_show(self):
        try:
            r = self.report = services.day_report(self.day.date().toPyDate())
        except Exception as ex:
            show_error(self, ex)
            return
        t = r.by_type
        values = {
            "net": (r.net, "good" if r.net >= 0 else "bad"), "revenue": (r.revenue,), "cost": (r.cost,),
            "expenses": (r.expenses,), "cash": (t.get(services.CASH),), "kaspi": (t.get(services.KASPI),),
            "mixed": (t.get(services.MIXED),), "paid": (r.debt_paid,),
            "new_debts": (r.new_debts, "bad" if r.new_debts else None), "debts_total": (r.debts_total,),
        }
        for key, card in self.cards.items():
            card.set(*values[key])
        # «Аралас» уже разложен на Наличку и Kaspi; карточка — только для старых записей без разбивки
        self._layout_cards(hidden=set() if t.get(services.MIXED) else {"mixed"})

    def send(self):
        if not self.report:
            return
        if not config.BOT_TOKEN:
            QMessageBox.warning(self, "Telegram", "BOT_TOKEN не задан в файле .env")
            return
        notify(services.format_report(self.report, html=False))
        QMessageBox.information(self, "Telegram", "Отчёт отправлен подписчикам")


# ====================================================================== Пользователи (только админ)

class UsersPage(BasePage):
    title = "Пользователи"
    empty_text = "Пользователей нет."
    search_hint = "Поиск по логину или магазину"
    columns = [
        Column("Логин", lambda r: r.name, min_width=140),
        Column("Роль", lambda r: services.ROLE_NAMES.get(r.role, "Продавец")),
        Column("Магазин", lambda r: r.nameShop),
        Column("Статус", lambda r: "работает" if r.is_active else "отключён"),
    ]

    def muted_if(self, obj):
        return not obj.is_active

    def fetch(self, search, day):
        return services.list_users(search)

    def after_refresh(self, rows):
        active = [r for r in rows if r.is_active]
        self.summary.setText(f"{len(active)} работают · {len(rows) - len(active)} отключено")

    def build_side(self):
        card = self.side_card("Новый пользователь")
        self.hint = WrapLabel("Чтобы изменить роль, пароль или отключить пользователя, выберите его в таблице.",
                              "Muted")
        card.body.addWidget(self.hint)
        form = QFormLayout()
        form.setVerticalSpacing(10)
        self.login = QLineEdit(placeholderText="Например: aliya")
        self.shop = QLineEdit(text=self.main.seller.nameShop)
        self.role = combo(list(services.ROLE_NAMES.values()))
        self.password = QLineEdit(placeholderText="Минимум 4 символа", echoMode=QLineEdit.Password)
        self.password2 = QLineEdit(placeholderText="Повторите пароль", echoMode=QLineEdit.Password)
        form.addRow("Логин", self.login)
        form.addRow("Магазин", self.shop)
        form.addRow("Роль", self.role)
        self.password_label = label("Пароль")
        form.addRow(self.password_label, self.password)
        form.addRow("Повтор", self.password2)
        card.body.addLayout(form)
        self.save_btn = button("Создать пользователя", "primary", self.save)
        card.body.addWidget(self.save_btn)
        row = QHBoxLayout()
        self.cancel_btn = button("Отменить", None, self.table.clearSelection)
        self.active_btn = button("Отключить", "danger", self.toggle_active)
        row.addWidget(self.cancel_btn)
        row.addWidget(self.active_btn)
        card.body.addLayout(row)
        return card

    def _role_key(self):
        names = {v: k for k, v in services.ROLE_NAMES.items()}
        return names[self.role.currentText()]

    def on_select(self, obj):
        editing = obj is not None
        self.side_title.setText(f"Пользователь «{obj.name}»" if editing else "Новый пользователь")
        self.hint.setText("Новый пароль вводите, только если хотите его сменить." if editing else
                          "Чтобы изменить роль, пароль или отключить пользователя, выберите его в таблице.")
        self.login.setText(obj.name if editing else "")
        self.login.setEnabled(not editing)  # логин не меняем: по нему подписаны заказы и расходы
        self.shop.setText(obj.nameShop if editing else self.main.seller.nameShop)
        self.role.setCurrentText(services.ROLE_NAMES.get(obj.role, "Продавец") if editing else "Продавец")
        self.password_label.setText("Новый пароль" if editing else "Пароль")
        self.password.setPlaceholderText("Не менять" if editing else "Минимум 4 символа")
        self.password.clear()
        self.password2.clear()
        self.save_btn.setText("Сохранить изменения" if editing else "Создать пользователя")
        self.cancel_btn.setVisible(editing)
        self.active_btn.setVisible(editing)
        if editing:
            self.active_btn.setText("Отключить" if obj.is_active else "Включить")
            self.active_btn.setProperty("kind", "danger" if obj.is_active else "")
            self.active_btn.style().unpolish(self.active_btn)
            self.active_btn.style().polish(self.active_btn)

    def save(self):
        obj = self.selected()
        try:
            if obj:
                user = services.update_user(self.seller, obj.id, self.shop.text(), self._role_key(),
                                            self.password.text(), self.password2.text())
                done = f"Изменения для «{user.name}» сохранены"
            else:
                user = services.create_user(self.seller, self.shop.text(), self.login.text(), self._role_key(),
                                            self.password.text(), self.password2.text())
                done = f"Пользователь «{user.name}» создан"
        except Exception as ex:
            show_error(self, ex)
            return
        notify(f"👤 {done} — {self.seller}")
        self.table.clearSelection()
        self.refresh()
        QMessageBox.information(self, "Готово", done)

    def toggle_active(self):
        obj = self.selected()
        if not obj:
            return
        action = "Отключить" if obj.is_active else "Включить"
        if not ask(self, action, f"{action} пользователя «{obj.name}»?"):
            return
        try:
            services.set_user_active(self.seller, obj.id, not obj.is_active)
        except Exception as ex:
            show_error(self, ex)
            return
        notify(f"👤 {obj.name}: {'отключён' if obj.is_active else 'включён'} — {self.seller}")
        self.refresh()


# ====================================================================== окно

_login_window = None  # окно входа после «Выйти» (держим ссылку, чтобы его не удалил сборщик мусора)


class MainWindow(QMainWindow):
    # (название, страница, только для администратора)
    PAGES = [("Корзина", CartPage, False), ("Сауда", OrdersPage, False), ("Склад", StockPage, False),
             ("Товар қосу", ReceivePage, False), ("Қарыздар", DebtsPage, False), ("Расходы", ExpensesPage, False),
             ("Отчёт", ReportPage, False), ("Пользователи", UsersPage, True)]

    def __init__(self, seller):
        super().__init__()
        self.seller = seller
        self.is_admin = seller.is_admin
        self.setWindowTitle(f"Ағаш базар — {seller.name}")
        self.setWindowIcon(QIcon(str(config.BASE_DIR / "images" / "icon.png")))
        self.resize(1320, 780)

        root = QWidget(objectName="Root")
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        sidebar = QWidget(objectName="Sidebar")
        sidebar.setAttribute(Qt.WA_StyledBackground, True)
        sidebar.setFixedWidth(220)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(0, 0, 0, 16)
        side.addWidget(label("Ағаш базар", "Brand"))
        info = label(f"{seller.name} · {services.ROLE_NAMES.get(seller.role, 'Продавец').lower()}\n"
                     f"{seller.nameShop}", "UserInfo")
        info.setWordWrap(True)
        side.addWidget(info)

        self.nav = QListWidget(objectName="Nav")
        self.nav.setCursor(Qt.PointingHandCursor)
        self.stack = QStackedWidget()
        for title, page_class, admin_only in self.PAGES:
            if admin_only and not self.is_admin:
                continue
            self.nav.addItem(title)
            self.stack.addWidget(page_class(self))
        self.nav.currentRowChanged.connect(self.open_page)
        side.addWidget(self.nav, 1)
        self._logging_out = False
        for text, slot in (("Помощь", self.show_help), ("Выйти", self.logout)):
            btn = QPushButton(text, objectName="SideButton")
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(slot)
            side.addWidget(btn)

        layout.addWidget(sidebar)
        layout.addWidget(self.stack, 1)
        self.setCentralWidget(root)
        self.nav.setCurrentRow(0)

    def open_page(self, index):
        self.stack.setCurrentIndex(index)
        self.stack.widget(index).on_show()

    def show_help(self):
        QMessageBox.information(self, "Помощь", config.HELP_TEXT)

    def logout(self):
        """«Выйти» — выход из учётной записи: возвращаемся на окно входа, касса не закрывается."""
        if not ask(self, "Выход", f"Выйти из учётной записи «{self.seller.name}»?"):
            return
        from views.userAuthView import AuthWindow  # здесь, чтобы не было циклического импорта
        global _login_window
        _login_window = AuthWindow()
        _login_window.login_name.setText(self.seller.name)
        _login_window.show()
        _login_window.login_pass.setFocus()
        self._logging_out = True
        self.setAttribute(Qt.WA_DeleteOnClose)  # окно больше не нужно — освобождаем память
        self.close()

    def closeEvent(self, event):
        # крестик окна закрывает кассу целиком; при «Выйти» уже спросили
        if not self._logging_out and not ask(self, "Выход", "Закрыть кассу?"):
            event.ignore()
            return
        texts = [f"🚪 {self.seller.name} кассадан шықты"]
        if not self._logging_out:  # касса закрывается — копия всех долгов в бот, чтобы их не потерять
            try:
                texts.append(services.format_debts_list())
            except Exception:
                log.exception("Не удалось собрать список долгов для Telegram")
        thread = notify(*texts)
        if thread and not self._logging_out:  # при «Выйти» программа работает дальше — отправка дойдёт сама
            self._wait_for_send(thread, debts=len(texts) > 1)
        event.accept()

    SEND_WAIT = 10  # секунд ждём отправку в Telegram при закрытии

    def _wait_for_send(self, thread, debts):
        """Ждём, пока уведомления уйдут. Не успели — спрашиваем: подождать ещё или закрыть без отправки
        (иначе при выходе из программы отправка оборвётся и список долгов не дойдёт)."""
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            thread.join(timeout=self.SEND_WAIT)
        finally:
            QApplication.restoreOverrideCursor()
        while thread.is_alive():
            what = "Список долгов" if debts else "Уведомление о выходе"
            log.warning("Telegram: %s не отправлено за %s с (нет интернета?)", what.lower(), self.SEND_WAIT)
            if not debts or not self._ask_wait_more():
                log.warning("Telegram: касса закрыта без отправки — %s не дошло до бота", what.lower())
                return
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                thread.join(timeout=self.SEND_WAIT)
            finally:
                QApplication.restoreOverrideCursor()
        log.info("Telegram: отправка при закрытии кассы завершена")

    def _ask_wait_more(self) -> bool:
        box = QMessageBox(QMessageBox.Warning, "Telegram",
                          f"Список долгов ещё не отправлен в бот за {self.SEND_WAIT} секунд.\n"
                          "Возможно, нет интернета.\n\n"
                          "Подождать ещё или закрыть кассу без отправки?\n"
                          "(Долги в базе сохранятся в любом случае.)", parent=self)
        wait_btn = box.addButton("Подождать ещё", QMessageBox.AcceptRole)
        box.addButton("Закрыть без отправки", QMessageBox.RejectRole)
        box.setDefaultButton(wait_btn)
        box.exec_()
        return box.clickedButton() is wait_btn

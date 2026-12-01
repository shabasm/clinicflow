"""
apps/lab/tests.py

Automated tests for the Lab module.

  1. Helpers
  2. Validation functions and serializers
  3. Status transitions, results, bills and order status (serializer level)
  4. API tests through HTTP: RBAC, item actions, billing, results, reports

Run with:  python manage.py test apps.lab

Routes tested (registered in apps/lab/urls.py):
  tests/  orders/  items/  results/  reports/  bills/
"""
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework import serializers
from rest_framework.test import APITestCase

from apps.admin_module.models import (
    Consultation,
    DoctorProfile,
    LabBill,
    LabBillItem,
    LabOrder,
    LabOrderItem,
    LabReport,
    LabTest,
    Patient,
    Staff,
    Token,
)
from apps.lab.serializers import (
    LabBillSerializer,
    LabItemStatusSerializer,
    LabOrderItemSerializer,
    LabOrderSerializer,
    LabResultSerializer,
    LabTestSerializer,
    cost_validation,
    result_validation,
    test_name_validation,
)

S = LabOrderItem.Status
BASE = "/api/lab/"  # matches config/urls.py: path("api/lab/", include("apps.lab.urls"))


# ===========================================================================
# 1. HELPERS
# ===========================================================================
def make_technician():
    return Staff.objects.create(
        full_name="Tech One", gender="Male", date_of_birth=date(1990, 1, 1),
        phone="7777777777", role=Staff.Role.LAB_TECHNICIAN,
        joining_date=date(2021, 1, 1),
    )


def make_order(item_statuses):
    """Create a lab order with one item per status given. Returns (order, items)."""
    doc_staff = Staff.objects.create(
        full_name="Dr. Test", gender="Male", date_of_birth=date(1985, 1, 1),
        phone="9999999999", role=Staff.Role.DOCTOR, joining_date=date(2020, 1, 1),
    )
    doctor = DoctorProfile.objects.create(staff=doc_staff)
    patient = Patient.objects.create(
        full_name="Pat One", date_of_birth=date(1990, 1, 1),
        gender="Female", phone="8888888888", address="Test address",
    )
    token = Token.objects.create(
        doctor=doctor, patient=patient, date=date.today(),
        token_number=1, token_type=Token.Type.WALK_IN,
    )
    consultation = Consultation.objects.create(token=token, patient=patient, doctor=doctor)
    order = LabOrder.objects.create(consultation=consultation, patient=patient, doctor=doctor)

    items = []
    for i, status in enumerate(item_statuses):
        test = LabTest.objects.create(
            name=f"Test {i}", cost=Decimal("100.00"), normal_values="10-20",
        )
        items.append(LabOrderItem.objects.create(
            lab_order=order, test=test, test_name=test.name,
            cost=test.cost, status=status,
        ))
    return order, items


def make_bill(order, items, with_order_item_fk=True):
    total = Decimal("100.00") * len(items)
    bill = LabBill.objects.create(
        lab_order=order, patient=order.patient, subtotal=total, total=total,
    )
    for item in items:
        LabBillItem.objects.create(
            bill=bill, order_item=item if with_order_item_fk else None,
            test=item.test, test_name=item.test_name,
            unit_price=item.cost, line_total=item.cost,
        )
    return bill


def user_with_role(role, username):
    user = User.objects.create_user(username=username, password="pass12345")
    Staff.objects.create(
        user=user, full_name=username, gender="Male", date_of_birth="1990-01-01",
        phone="6666666666", role=role, joining_date="2021-01-01",
    )
    return user


# ===========================================================================
# 2. VALIDATION FUNCTIONS AND SIMPLE SERIALIZERS
# ===========================================================================
class ValidationFunctionTests(TestCase):
    def test_valid_test_names(self):
        self.assertEqual(test_name_validation("Vitamin B12"), "Vitamin B12")
        self.assertEqual(test_name_validation("Blood Sugar (Fasting)"), "Blood Sugar (Fasting)")
        self.assertEqual(test_name_validation("  CBC  "), "CBC")

    def test_invalid_test_names(self):
        for bad in ["A", " A ", "Blood@Test", "Test#1"]:
            with self.subTest(name=bad), self.assertRaises(serializers.ValidationError):
                test_name_validation(bad)

    def test_cost_must_be_positive(self):
        self.assertEqual(cost_validation(Decimal("10")), Decimal("10"))
        for bad in [Decimal("0"), Decimal("-5")]:
            with self.subTest(cost=bad), self.assertRaises(serializers.ValidationError):
                cost_validation(bad)

    def test_result_cannot_be_blank(self):
        self.assertEqual(result_validation("  Normal "), "Normal")
        with self.assertRaises(serializers.ValidationError):
            result_validation("   ")


class LabTestSerializerTests(TestCase):
    def test_valid_data(self):
        s = LabTestSerializer(data={"name": "CBC", "cost": "300.00"})
        self.assertTrue(s.is_valid(), s.errors)

    def test_zero_cost_rejected(self):
        s = LabTestSerializer(data={"name": "CBC", "cost": "0"})
        self.assertFalse(s.is_valid())
        self.assertIn("cost", s.errors)

    def test_bad_name_rejected(self):
        s = LabTestSerializer(data={"name": "CBC@@", "cost": "300"})
        self.assertFalse(s.is_valid())
        self.assertIn("name", s.errors)


# ===========================================================================
# 3. SERIALIZER-LEVEL BUSINESS LOGIC
# ===========================================================================
class LabOrderItemSerializerTests(TestCase):
    def test_name_and_cost_are_copied_from_test(self):
        order, _ = make_order([])
        test = LabTest.objects.create(name="Lipid Profile", cost=Decimal("450.00"))
        s = LabOrderItemSerializer(data={"lab_order": order.id, "test": test.id})
        self.assertTrue(s.is_valid(), s.errors)
        item = s.save()
        self.assertEqual(item.test_name, "Lipid Profile")
        self.assertEqual(item.cost, Decimal("450.00"))
        self.assertEqual(item.status, S.RECOMMENDED)

    def test_snapshot_cost_survives_price_change(self):
        _, [item] = make_order([S.RECOMMENDED])
        item.test.cost = Decimal("999.00")
        item.test.save()
        item.refresh_from_db()
        self.assertEqual(item.cost, Decimal("100.00"))

    def test_same_test_cannot_be_added_twice_to_one_order(self):
        order, [item] = make_order([S.RECOMMENDED])
        s = LabOrderItemSerializer(data={"lab_order": order.id, "test": item.test_id})
        self.assertFalse(s.is_valid())


class LabItemStatusTransitionTests(TestCase):
    def check(self, current, new):
        _, [item] = make_order([current])
        return LabItemStatusSerializer(item, data={"status": new}).is_valid()

    def test_allowed_transitions(self):
        allowed = [
            (S.RECOMMENDED, S.SELECTED), (S.RECOMMENDED, S.DECLINED),
            (S.SELECTED, S.DECLINED), (S.PAID, S.IN_PROGRESS),
        ]
        for current, new in allowed:
            with self.subTest(current=current, new=new):
                self.assertTrue(self.check(current, new))

    def test_blocked_transitions(self):
        blocked = [
            (S.RECOMMENDED, S.PAID), (S.RECOMMENDED, S.COMPLETED),
            (S.DECLINED, S.SELECTED), (S.COMPLETED, S.IN_PROGRESS),
            (S.PAID, S.DECLINED), (S.SELECTED, S.IN_PROGRESS),
        ]
        for current, new in blocked:
            with self.subTest(current=current, new=new):
                self.assertFalse(self.check(current, new))


class LabResultSerializerTests(TestCase):
    def setUp(self):
        self.tech = make_technician()

    def save_result(self, item, text="  12.5  "):
        s = LabResultSerializer(data={"order_item": item.id, "result": text})
        self.assertTrue(s.is_valid(), s.errors)
        return s.save(technician=self.tech)

    def test_saving_result_completes_item_and_creates_report(self):
        order, [item] = make_order([S.PAID])
        result = self.save_result(item)

        item.refresh_from_db()
        self.assertEqual(item.status, S.COMPLETED)
        self.assertEqual(item.completed_date, timezone.localdate())
        self.assertEqual(result.result, "12.5")            # stripped
        self.assertEqual(result.reference_range, "10-20")  # defaulted from test
        self.assertEqual(result.report.lab_order, order)
        self.assertEqual(result.report.status, LabReport.Status.COMPLETED)

    def test_in_progress_item_is_accepted(self):
        _, [item] = make_order([S.IN_PROGRESS])
        self.save_result(item)
        item.refresh_from_db()
        self.assertEqual(item.status, S.COMPLETED)

    def test_result_rejected_for_wrong_status(self):
        for status in [S.RECOMMENDED, S.SELECTED, S.DECLINED, S.CANCELLED, S.COMPLETED]:
            with self.subTest(status=status):
                _, [item] = make_order([status])
                s = LabResultSerializer(data={"order_item": item.id, "result": "5"})
                self.assertFalse(s.is_valid())
                self.assertIn("order_item", s.errors)

    def test_blank_result_rejected(self):
        _, [item] = make_order([S.PAID])
        s = LabResultSerializer(data={"order_item": item.id, "result": "   "})
        self.assertFalse(s.is_valid())
        self.assertIn("result", s.errors)

    def test_report_is_partial_until_all_tests_done(self):
        order, [a, b] = make_order([S.PAID, S.PAID])
        self.save_result(a)
        report = LabReport.objects.get(lab_order=order)
        self.assertEqual(report.status, LabReport.Status.PARTIALLY_COMPLETED)
        self.save_result(b)
        report.refresh_from_db()
        self.assertEqual(report.status, LabReport.Status.COMPLETED)
        self.assertEqual(LabReport.objects.filter(lab_order=order).count(), 1)

    def test_declined_items_do_not_block_report_completion(self):
        order, [paid, _declined] = make_order([S.PAID, S.DECLINED])
        self.save_result(paid)
        report = LabReport.objects.get(lab_order=order)
        self.assertEqual(report.status, LabReport.Status.COMPLETED)

    def test_item_cannot_get_second_result(self):
        _, [item] = make_order([S.PAID])
        self.save_result(item)
        s = LabResultSerializer(data={"order_item": item.id, "result": "again"})
        self.assertFalse(s.is_valid())


class LabBillSerializerTests(TestCase):
    def pay(self, bill, status="Paid"):
        s = LabBillSerializer(bill, data={"payment_status": status}, partial=True)
        return s, s.is_valid()

    def test_paying_bill_marks_selected_items_paid(self):
        order, [item] = make_order([S.SELECTED])
        bill = make_bill(order, [item])
        s, valid = self.pay(bill)
        self.assertTrue(valid, s.errors)
        s.save()

        bill.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(bill.payment_status, LabBill.PaymentStatus.PAID)
        self.assertIsNotNone(bill.paid_at)
        self.assertEqual(item.status, S.PAID)
        self.assertEqual(item.paid_date, timezone.localdate())

    def test_fallback_to_test_id_when_order_item_missing(self):
        order, [item] = make_order([S.SELECTED])
        bill = make_bill(order, [item], with_order_item_fk=False)
        s, valid = self.pay(bill)
        self.assertTrue(valid, s.errors)
        s.save()
        item.refresh_from_db()
        self.assertEqual(item.status, S.PAID)

    def test_unbilled_items_are_not_marked_paid(self):
        order, [billed, other] = make_order([S.SELECTED, S.SELECTED])
        bill = make_bill(order, [billed])
        s, _ = self.pay(bill)
        s.save()
        other.refresh_from_db()
        self.assertEqual(other.status, S.SELECTED)

    def test_paid_bill_cannot_go_back_to_pending(self):
        order, [item] = make_order([S.SELECTED])
        bill = make_bill(order, [item])
        s, _ = self.pay(bill)
        s.save()
        bill.refresh_from_db()
        s2, valid = self.pay(bill, "Pending")
        self.assertFalse(valid)
        self.assertIn("payment_status", s2.errors)

    def test_client_cannot_change_amounts(self):
        order, [item] = make_order([S.SELECTED])
        bill = make_bill(order, [item])
        s = LabBillSerializer(bill, data={"total": "1.00", "subtotal": "1.00"}, partial=True)
        self.assertTrue(s.is_valid())
        s.save()
        bill.refresh_from_db()
        self.assertEqual(bill.total, Decimal("100.00"))


class LabOrderStatusTests(TestCase):
    def status_of(self, statuses):
        order, _ = make_order(statuses)
        return order.overall_status

    def test_overall_status(self):
        self.assertEqual(self.status_of([]), "Empty")
        self.assertEqual(self.status_of([S.COMPLETED, S.COMPLETED]), "Completed")
        self.assertEqual(self.status_of([S.COMPLETED, S.IN_PROGRESS]), "In Progress")
        self.assertEqual(self.status_of([S.SELECTED, S.PAID]), "Open")
        self.assertEqual(self.status_of([S.DECLINED, S.DECLINED]), "Declined")
        self.assertEqual(self.status_of([S.CANCELLED]), "Cancelled")
        self.assertEqual(self.status_of([S.DECLINED, S.COMPLETED]), "Completed")

    def test_order_without_report_serializes_null_report_id(self):
        order, _ = make_order([S.SELECTED])
        data = LabOrderSerializer(order).data
        self.assertIsNone(data.get("report_id"))


# ===========================================================================
# 4. API TESTS (real HTTP requests through DRF's test client)
# ===========================================================================
class LabApiBase(APITestCase):
    def setUp(self):
        self.tech = make_technician()
        self.tech_user = User.objects.create_user(username="tech", password="pass12345")
        self.tech.user = self.tech_user
        self.tech.save()
        self.client.force_authenticate(self.tech_user)

    def post(self, path, data=None):
        return self.client.post(f"{BASE}{path}", data or {}, format="json")


# ---------------------------------------------------------------------------
# RBAC
# ---------------------------------------------------------------------------
class LabPermissionTests(LabApiBase):
    ENDPOINTS = ["tests/", "orders/", "items/", "results/", "reports/", "bills/"]

    def test_lab_technician_can_access_all_endpoints(self):
        for path in self.ENDPOINTS:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(f"{BASE}{path}").status_code, 200)

    def test_other_roles_are_forbidden(self):
        for role in [Staff.Role.RECEPTIONIST, Staff.Role.DOCTOR, Staff.Role.PHARMACIST]:
            self.client.force_authenticate(user_with_role(role, f"u_{role[:3]}"))
            for path in self.ENDPOINTS:
                with self.subTest(role=role, path=path):
                    self.assertEqual(self.client.get(f"{BASE}{path}").status_code, 403)

    def test_anonymous_is_rejected(self):
        self.client.force_authenticate(None)
        for path in self.ENDPOINTS:
            with self.subTest(path=path):
                self.assertIn(self.client.get(f"{BASE}{path}").status_code, (401, 403))

    def test_doctor_cannot_enter_results(self):
        _, [item] = make_order([S.PAID])
        self.client.force_authenticate(user_with_role(Staff.Role.DOCTOR, "doc_user"))
        r = self.post("results/", {"order_item": item.id, "result": "5"})
        self.assertEqual(r.status_code, 403)
        item.refresh_from_db()
        self.assertEqual(item.status, S.PAID)


class LabPermissionEdgeCaseTests(LabApiBase):
    def test_user_without_staff_record_is_forbidden(self):
        plain = User.objects.create_user(username="plain", password="pass12345")
        self.client.force_authenticate(plain)
        for path in LabPermissionTests.ENDPOINTS:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(f"{BASE}{path}").status_code, 403)

    def test_inactive_technician_is_forbidden(self):
        self.tech.is_active = False
        self.tech.save()
        self.assertEqual(self.client.get(f"{BASE}items/").status_code, 403)

    def test_superuser_can_read_lab_data(self):
        admin = User.objects.create_superuser(username="admin", password="pass12345")
        self.client.force_authenticate(admin)
        for path in LabPermissionTests.ENDPOINTS:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(f"{BASE}{path}").status_code, 200)

    def test_superuser_cannot_enter_results(self):
        # Passes the permission check, but has no Staff record to record as technician.
        _, [item] = make_order([S.PAID])
        admin = User.objects.create_superuser(username="admin", password="pass12345")
        self.client.force_authenticate(admin)
        r = self.post("results/", {"order_item": item.id, "result": "5"})
        self.assertEqual(r.status_code, 400)
        item.refresh_from_db()
        self.assertEqual(item.status, S.PAID)

    def test_superuser_cannot_release_report(self):
        order, [item] = make_order([S.PAID])
        self.post("results/", {"order_item": item.id, "result": "ok"})  # as technician
        report = LabReport.objects.get(lab_order=order)

        admin = User.objects.create_superuser(username="admin", password="pass12345")
        self.client.force_authenticate(admin)
        self.assertEqual(self.post(f"reports/{report.id}/release/").status_code, 400)
        report.refresh_from_db()
        self.assertEqual(report.status, LabReport.Status.COMPLETED)  # not released


# ---------------------------------------------------------------------------
# Item actions
# ---------------------------------------------------------------------------
class LabItemActionTests(LabApiBase):
    def test_list_hides_unpaid_items_by_default(self):
        make_order([S.RECOMMENDED, S.SELECTED, S.DECLINED, S.PAID])
        r = self.client.get(f"{BASE}items/")
        rows = r.data["results"] if isinstance(r.data, dict) else r.data
        self.assertEqual([row["status"] for row in rows], [S.PAID])

    def test_start_moves_paid_to_in_progress(self):
        _, [item] = make_order([S.PAID])
        r = self.post(f"items/{item.id}/start/")
        self.assertEqual(r.status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.status, S.IN_PROGRESS)

    def test_start_rejected_if_not_paid(self):
        _, [item] = make_order([S.SELECTED])
        self.assertEqual(self.post(f"items/{item.id}/start/").status_code, 400)

    def test_select_sets_status_and_date(self):
        _, [item] = make_order([S.RECOMMENDED])
        self.assertEqual(self.post(f"items/{item.id}/select/").status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.status, S.SELECTED)
        self.assertEqual(item.selected_date, timezone.localdate())

    def test_decline_sets_status_and_date(self):
        _, [item] = make_order([S.SELECTED])
        self.assertEqual(self.post(f"items/{item.id}/decline/").status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.status, S.DECLINED)
        self.assertEqual(item.declined_date, timezone.localdate())

    def test_cannot_decline_a_paid_test(self):
        _, [item] = make_order([S.PAID])
        self.assertEqual(self.post(f"items/{item.id}/decline/").status_code, 400)

    def test_cancel_completed_test_rejected(self):
        _, [item] = make_order([S.COMPLETED])
        self.assertEqual(self.post(f"items/{item.id}/cancel/").status_code, 400)

    def test_cancel_paid_test_sets_cancelled(self):
        _, [item] = make_order([S.PAID])
        self.assertEqual(self.post(f"items/{item.id}/cancel/").status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.status, S.CANCELLED)

    def test_cancel_recommended_test_becomes_declined(self):
        _, [item] = make_order([S.RECOMMENDED])
        self.assertEqual(self.post(f"items/{item.id}/cancel/").status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.status, S.DECLINED)
        self.assertEqual(item.declined_date, timezone.localdate())


# ---------------------------------------------------------------------------
# Billing
# ---------------------------------------------------------------------------
class LabBillingApiTests(LabApiBase):
    def test_bill_selected_tests(self):
        order, [a, b] = make_order([S.SELECTED, S.SELECTED])
        r = self.post(f"orders/{order.id}/bill/", {"item_ids": [a.id, b.id]})
        self.assertEqual(r.status_code, 200, r.data)

        bill = LabBill.objects.get(lab_order=order)
        self.assertEqual(bill.items.count(), 2)
        self.assertEqual(bill.subtotal, Decimal("200.00"))
        self.assertEqual(bill.total, Decimal("200.00"))
        self.assertEqual(bill.payment_status, LabBill.PaymentStatus.PAID)
        for item in (a, b):
            item.refresh_from_db()
            self.assertEqual(item.status, S.PAID)
            self.assertEqual(item.paid_date, timezone.localdate())

    def test_bill_requires_items(self):
        order, _ = make_order([S.SELECTED])
        self.assertEqual(self.post(f"orders/{order.id}/bill/", {"item_ids": []}).status_code, 400)

    def test_bill_rejects_items_from_another_order(self):
        order, _ = make_order([S.SELECTED])
        _, [foreign] = make_order([S.SELECTED])
        r = self.post(f"orders/{order.id}/bill/", {"item_ids": [foreign.id]})
        self.assertEqual(r.status_code, 400)
        self.assertFalse(LabBill.objects.filter(lab_order=order).exists())

    def test_already_paid_test_cannot_be_billed_twice(self):
        order, [item] = make_order([S.SELECTED])
        self.post(f"orders/{order.id}/bill/", {"item_ids": [item.id]})
        r = self.post(f"orders/{order.id}/bill/", {"item_ids": [item.id]})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(LabBill.objects.get(lab_order=order).items.count(), 1)

    def test_second_billing_adds_to_same_bill(self):
        order, [a, b] = make_order([S.SELECTED, S.SELECTED])
        self.post(f"orders/{order.id}/bill/", {"item_ids": [a.id]})
        self.post(f"orders/{order.id}/bill/", {"item_ids": [b.id]})
        bill = LabBill.objects.get(lab_order=order)
        self.assertEqual(LabBill.objects.filter(lab_order=order).count(), 1)
        self.assertEqual(bill.total, Decimal("200.00"))

    def test_declined_test_cannot_be_billed(self):
        # Expected business rule. This FAILS until the view blocks Declined items:
        # invalid_items = items_to_bill.exclude(status=LabOrderItem.Status.SELECTED)
        order, [item] = make_order([S.DECLINED])
        r = self.post(f"orders/{order.id}/bill/", {"item_ids": [item.id]})
        self.assertEqual(r.status_code, 400)
        item.refresh_from_db()
        self.assertEqual(item.status, S.DECLINED)

    def test_pay_endpoint_on_pending_bill(self):
        order, [item] = make_order([S.SELECTED])
        bill = make_bill(order, [item])
        self.assertEqual(self.post(f"bills/{bill.id}/pay/").status_code, 200)
        bill.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(bill.payment_status, LabBill.PaymentStatus.PAID)
        self.assertIsNotNone(bill.paid_at)
        self.assertEqual(item.status, S.PAID)


# ---------------------------------------------------------------------------
# Results and reports
# ---------------------------------------------------------------------------
class LabResultAndReportApiTests(LabApiBase):
    def test_result_uses_logged_in_technician(self):
        other = make_technician()  # a different staff member
        _, [item] = make_order([S.PAID])
        r = self.post("results/", {"order_item": item.id, "result": "12", "technician": other.id})
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(r.data["technician"], self.tech.id)  # body value ignored
        item.refresh_from_db()
        self.assertEqual(item.status, S.COMPLETED)

    def test_result_rejected_for_unpaid_test(self):
        _, [item] = make_order([S.SELECTED])
        r = self.post("results/", {"order_item": item.id, "result": "12"})
        self.assertEqual(r.status_code, 400)

    def test_release_blocked_until_all_tests_done(self):
        order, [a, _b] = make_order([S.PAID, S.PAID])
        self.post("results/", {"order_item": a.id, "result": "ok"})
        report = LabReport.objects.get(lab_order=order)
        r = self.post(f"reports/{report.id}/release/")
        self.assertEqual(r.status_code, 400)
        report.refresh_from_db()
        self.assertEqual(report.status, LabReport.Status.PARTIALLY_COMPLETED)

    def test_release_succeeds_and_cannot_repeat(self):
        order, [item] = make_order([S.PAID])
        self.post("results/", {"order_item": item.id, "result": "ok"})
        report = LabReport.objects.get(lab_order=order)

        r = self.post(f"reports/{report.id}/release/", {"summary_notes": "  All normal  "})
        self.assertEqual(r.status_code, 200, r.data)
        report.refresh_from_db()
        self.assertEqual(report.status, LabReport.Status.RELEASED)
        self.assertEqual(report.released_by, self.tech)
        self.assertIsNotNone(report.released_at)
        self.assertEqual(report.summary_notes, "All normal")

        self.assertEqual(self.post(f"reports/{report.id}/release/").status_code, 400)

    def test_full_workflow_select_bill_start_result_release(self):
        order, [item] = make_order([S.RECOMMENDED])
        self.assertEqual(self.post(f"items/{item.id}/select/").status_code, 200)
        self.assertEqual(
            self.post(f"orders/{order.id}/bill/", {"item_ids": [item.id]}).status_code, 200
        )
        self.assertEqual(self.post(f"items/{item.id}/start/").status_code, 200)
        self.assertEqual(
            self.post("results/", {"order_item": item.id, "result": "14.2"}).status_code, 201
        )
        report = LabReport.objects.get(lab_order=order)
        self.assertEqual(self.post(f"reports/{report.id}/release/").status_code, 200)

        r = self.client.get(f"{BASE}orders/{order.id}/")
        self.assertEqual(r.data["overall_status"], "Completed")
        self.assertEqual(r.data["report_status"], "Released")
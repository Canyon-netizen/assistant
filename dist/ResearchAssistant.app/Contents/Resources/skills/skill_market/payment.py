"""
Payment - 付费机制

提供付费 Skill 支付功能（mock）。
"""

from typing import Dict, Any
from dataclasses import dataclass
from enum import Enum
import uuid


class PaymentStatus(Enum):
    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"
    REFUNDED = "refunded"


@dataclass
class Payment:
    payment_id: str
    skill_id: str
    user_id: str
    amount: float
    currency: str = "USD"
    status: PaymentStatus = PaymentStatus.PENDING


class PaymentService:
    """支付服务"""

    def __init__(self):
        self.payments: Dict[str, Payment] = {}
        self.purchases: Dict[str, set] = {}

    def create_payment(self, skill_id: str, user_id: str, amount: float) -> Payment:
        """创建支付"""
        payment = Payment(
            payment_id=str(uuid.uuid4()),
            skill_id=skill_id,
            user_id=user_id,
            amount=amount
        )
        self.payments[payment.payment_id] = payment
        return payment

    def complete_payment(self, payment_id: str) -> bool:
        """完成支付"""
        if payment_id in self.payments:
            self.payments[payment_id].status = PaymentStatus.COMPLETED
            payment = self.payments[payment_id]
            if payment.user_id not in self.purchases:
                self.purchases[payment.user_id] = set()
            self.purchases[payment.user_id].add(payment.skill_id)
            return True
        return False

    def fail_payment(self, payment_id: str) -> bool:
        """支付失败"""
        if payment_id in self.payments:
            self.payments[payment_id].status = PaymentStatus.FAILED
            return True
        return False

    def refund_payment(self, payment_id: str) -> bool:
        """退款"""
        if payment_id in self.payments:
            self.payments[payment_id].status = PaymentStatus.REFUNDED
            payment = self.payments[payment_id]
            if payment.user_id in self.purchases:
                self.purchases[payment.user_id].discard(payment.skill_id)
            return True
        return False

    def get_payment(self, payment_id: str) -> Payment:
        """获取支付"""
        return self.payments.get(payment_id)

    def check_purchased(self, user_id: str, skill_id: str) -> bool:
        """检查是否已购买"""
        return skill_id in self.purchases.get(user_id, set())

    def get_user_purchases(self, user_id: str) -> set:
        """获取用户购买列表"""
        return self.purchases.get(user_id, set())

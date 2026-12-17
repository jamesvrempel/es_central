import frappe
from frappe import _
from frappe.model.document import Document


class ESCentralApp(Document):
	def validate(self):
		if self.update_mode == "Automatic" and not self.managed:
			frappe.throw(_("{0} is not managed by ES Central, so it cannot be updated automatically.").format(self.app_name))

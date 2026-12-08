package main

import (
	"os"
	"strconv"

	"newapi-manager/internal/notify"
)

func importLegacyCheckinEmail(service *notify.Service) error {
	email := notify.EmailConfig{
		SMTPServer: os.Getenv("CHECKIN_ALERT_SMTP_SERVER"),
		EmailUser:  os.Getenv("CHECKIN_ALERT_SMTP_USER"),
		EmailPass:  os.Getenv("CHECKIN_ALERT_SMTP_PASSWORD"),
		EmailTo:    os.Getenv("CHECKIN_ALERT_EMAIL_TO"),
	}
	if email == (notify.EmailConfig{}) {
		return nil
	}
	port, err := strconv.Atoi(env("CHECKIN_ALERT_SMTP_PORT", "465"))
	if err != nil || port < 1 {
		port = -1
	}
	email.SMTPPort = port
	return service.ImportEmail(email)
}
